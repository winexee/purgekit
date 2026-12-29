//! Symlink-safe, hardlink-deduplicated, bounded-memory Large Files & Top Directories analyzer.

use std::collections::HashSet;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use crate::json_codec::escape_json;

#[derive(Debug, Clone)]
pub struct LargeFileEntry {
    pub path: String,
    pub name: String,
    pub size_bytes: u64,
    pub modified_epoch: u64,
    pub kind: String,
}

#[derive(Debug, Clone)]
pub struct TopDirEntry {
    pub path: String,
    pub name: String,
    pub size_bytes: u64,
    pub file_count: u64,
}

#[derive(Debug, Clone, Default)]
pub struct LargeFilesReport {
    pub files: Vec<LargeFileEntry>,
    pub top_dirs: Vec<TopDirEntry>,
    pub scanned_files: u64,
    pub inaccessible_count: u64,
    pub skipped_symlinks: u64,
    pub deduplicated_hardlinks: u64,
}

fn classify_file_kind(path: &Path) -> &'static str {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();

    match ext.as_str() {
        "mp4" | "mkv" | "avi" | "mov" | "webm" | "flv" | "wmv" => "video",
        "iso" | "img" | "qcow2" | "vdi" | "vmdk" | "raw" => "disk_image",
        "zip" | "tar" | "gz" | "xz" | "bz2" | "zst" | "7z" | "rar" | "deb" | "rpm" | "appimage" => {
            "archive"
        }
        "pdf" | "doc" | "docx" | "odt" | "ppt" | "pptx" | "xls" | "xlsx" | "csv" => "document",
        "mp3" | "flac" | "wav" | "ogg" | "m4a" => "audio",
        "png" | "jpg" | "jpeg" | "webp" | "psd" | "xcf" | "tiff" => "image",
        _ => "other",
    }
}

fn file_mtime_epoch(meta: &fs::Metadata) -> u64 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// Scans `$HOME` (never following symlinks, deduplicating hardlinks via `(dev, ino)`,
/// bounding memory to `max_files`, and reporting inaccessible entries).
/// If `emit_progress` is true, writes lightweight JSON progress lines to stderr every 2000 files.
pub fn analyze_large_files(
    home_dir: &Path,
    min_bytes: u64,
    max_files: usize,
    max_dirs: usize,
) -> LargeFilesReport {
    analyze_large_files_with_progress(home_dir, min_bytes, max_files, max_dirs, false)
}

pub fn analyze_large_files_with_progress(
    home_dir: &Path,
    min_bytes: u64,
    max_files: usize,
    max_dirs: usize,
    emit_progress: bool,
) -> LargeFilesReport {
    let mut report = LargeFilesReport::default();
    let Ok(canonical_home) = fs::canonicalize(home_dir) else {
        report.inaccessible_count += 1;
        return report;
    };

    let Ok(top_entries) = fs::read_dir(&canonical_home) else {
        report.inaccessible_count += 1;
        return report;
    };

    let trash_dir = canonical_home.join(".local/share/Trash");
    // Only store `(st_dev, st_ino)` for files with `nlink > 1` so memory stays tiny!
    let mut seen_hardlinks: HashSet<(u64, u64)> = HashSet::new();
    let trim_threshold = max_files.saturating_mul(2).max(64);

    for entry in top_entries.flatten() {
        let path = entry.path();
        let meta = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(_) => {
                report.inaccessible_count += 1;
                continue;
            }
        };
        if meta.file_type().is_symlink() {
            report.skipped_symlinks += 1;
            continue;
        }

        let name = entry.file_name().to_string_lossy().to_string();

        if meta.is_file() {
            if meta.nlink() > 1 && !seen_hardlinks.insert((meta.dev(), meta.ino())) {
                report.deduplicated_hardlinks += 1;
                continue;
            }
            report.scanned_files += 1;
            let len = meta.len();
            if len >= min_bytes {
                report.files.push(LargeFileEntry {
                    path: path.to_string_lossy().to_string(),
                    name,
                    size_bytes: len,
                    modified_epoch: file_mtime_epoch(&meta),
                    kind: classify_file_kind(&path).to_string(),
                });
            }
        } else if meta.is_dir() {
            let mut dir_bytes = 0u64;
            let mut dir_files = 0u64;
            let mut ctx = WalkContext {
                canonical_home: &canonical_home,
                trash_dir: &trash_dir,
                min_bytes,
                max_files,
                trim_threshold,
                emit_progress,
                seen_hardlinks: &mut seen_hardlinks,
                dir_bytes: &mut dir_bytes,
                dir_files: &mut dir_files,
                report: &mut report,
            };
            walk_for_large(&path, &mut ctx);
            if dir_bytes > 0 {
                report.top_dirs.push(TopDirEntry {
                    path: path.to_string_lossy().to_string(),
                    name,
                    size_bytes: dir_bytes,
                    file_count: dir_files,
                });
            }
        }
    }

    report
        .files
        .sort_by_key(|a| std::cmp::Reverse(a.size_bytes));
    report.files.truncate(max_files);

    report
        .top_dirs
        .sort_by_key(|a| std::cmp::Reverse(a.size_bytes));
    report.top_dirs.truncate(max_dirs);

    report
}

struct WalkContext<'a> {
    canonical_home: &'a Path,
    trash_dir: &'a Path,
    min_bytes: u64,
    max_files: usize,
    trim_threshold: usize,
    emit_progress: bool,
    seen_hardlinks: &'a mut HashSet<(u64, u64)>,
    dir_bytes: &'a mut u64,
    dir_files: &'a mut u64,
    report: &'a mut LargeFilesReport,
}

fn walk_for_large(dir: &Path, ctx: &mut WalkContext<'_>) {
    if dir == ctx.trash_dir {
        return;
    }

    let entries = match fs::read_dir(dir) {
        Ok(rd) => rd,
        Err(_) => {
            ctx.report.inaccessible_count += 1;
            return;
        }
    };

    for entry in entries.flatten() {
        let path: PathBuf = entry.path();
        let meta = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(_) => {
                ctx.report.inaccessible_count += 1;
                continue;
            }
        };
        let ft = meta.file_type();
        if ft.is_symlink() {
            ctx.report.skipped_symlinks += 1;
            continue;
        }
        if ft.is_dir() {
            if path == ctx.trash_dir {
                continue;
            }
            if let Ok(canon) = fs::canonicalize(&path) {
                if !canon.starts_with(ctx.canonical_home) {
                    ctx.report.skipped_symlinks += 1;
                    continue;
                }
            } else {
                ctx.report.inaccessible_count += 1;
                continue;
            }
            walk_for_large(&path, ctx);
        } else if ft.is_file() {
            // Prevent hardlink double-counting via (dev, ino)
            if meta.nlink() > 1 && !ctx.seen_hardlinks.insert((meta.dev(), meta.ino())) {
                ctx.report.deduplicated_hardlinks += 1;
                continue;
            }

            let len = meta.len();
            *ctx.dir_bytes = ctx.dir_bytes.saturating_add(len);
            *ctx.dir_files += 1;
            ctx.report.scanned_files += 1;

            if ctx.emit_progress && ctx.report.scanned_files.is_multiple_of(2000) {
                eprintln!(
                    "{{\"scanned_files\":{},\"found_files\":{},\"inaccessible\":{}}}",
                    ctx.report.scanned_files,
                    ctx.report.files.len(),
                    ctx.report.inaccessible_count
                );
            }

            if len >= ctx.min_bytes {
                let name = entry.file_name().to_string_lossy().to_string();
                ctx.report.files.push(LargeFileEntry {
                    path: path.to_string_lossy().to_string(),
                    name,
                    size_bytes: len,
                    modified_epoch: file_mtime_epoch(&meta),
                    kind: classify_file_kind(&path).to_string(),
                });
                // Bound memory usage by periodically trimming to top `max_files`
                if ctx.report.files.len() > ctx.trim_threshold {
                    ctx.report
                        .files
                        .sort_by_key(|a| std::cmp::Reverse(a.size_bytes));
                    ctx.report.files.truncate(ctx.max_files);
                }
            }
        }
    }
}

pub fn large_files_report_to_json(report: &LargeFilesReport) -> String {
    let files_json: Vec<String> = report
        .files
        .iter()
        .map(|f| {
            format!(
                "{{\"path\":{},\"name\":{},\"size_bytes\":{},\"modified_epoch\":{},\"kind\":{}}}",
                escape_json(&f.path),
                escape_json(&f.name),
                f.size_bytes,
                f.modified_epoch,
                escape_json(&f.kind)
            )
        })
        .collect();

    let dirs_json: Vec<String> = report
        .top_dirs
        .iter()
        .map(|d| {
            format!(
                "{{\"path\":{},\"name\":{},\"size_bytes\":{},\"file_count\":{}}}",
                escape_json(&d.path),
                escape_json(&d.name),
                d.size_bytes,
                d.file_count
            )
        })
        .collect();

    format!(
        "{{\"scanned_files\":{},\"inaccessible_count\":{},\"skipped_symlinks\":{},\"deduplicated_hardlinks\":{},\"files\":[{}],\"top_dirs\":[{}]}}",
        report.scanned_files,
        report.inaccessible_count,
        report.skipped_symlinks,
        report.deduplicated_hardlinks,
        files_json.join(","),
        dirs_json.join(",")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::time::SystemTime;

    #[test]
    fn finds_large_files_deduplicates_hardlinks_and_skips_symlinks_and_trash() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let fake_home = std::env::temp_dir().join(format!("purgekit_large_{nanos}"));
        let downloads = fake_home.join("Downloads");
        let trash = fake_home.join(".local/share/Trash/files");
        let external = std::env::temp_dir().join(format!("purgekit_ext_{nanos}"));

        fs::create_dir_all(&downloads).unwrap();
        fs::create_dir_all(&trash).unwrap();
        fs::create_dir_all(&external).unwrap();

        let movie = downloads.join("movie.mp4");
        fs::write(&movie, vec![0u8; 4096]).unwrap();
        // Hardlink to movie.mp4 must NOT be double-counted!
        fs::hard_link(&movie, downloads.join("movie_link.mp4")).unwrap();

        fs::write(downloads.join("small.txt"), vec![0u8; 100]).unwrap();
        fs::write(trash.join("trashed.iso"), vec![0u8; 8192]).unwrap();
        fs::write(external.join("outside.bin"), vec![0u8; 8192]).unwrap();
        symlink(&external, downloads.join("ext_link")).unwrap();

        let report = analyze_large_files(&fake_home, 1024, 50, 10);
        assert_eq!(report.files.len(), 1);
        assert_eq!(report.deduplicated_hardlinks, 1);
        assert_eq!(report.skipped_symlinks, 1);
        assert_eq!(report.top_dirs.len(), 1);
        assert_eq!(report.top_dirs[0].size_bytes, 4096 + 100);

        let _ = fs::remove_dir_all(&fake_home);
        let _ = fs::remove_dir_all(&external);
    }
}

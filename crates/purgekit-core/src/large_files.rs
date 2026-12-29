//! Symlink-safe Large Files & Top Directories disk analyzer for `$HOME`.

use std::fs;
use std::path::{Path, PathBuf};

use crate::json_codec::escape_json;

#[derive(Debug, Clone)]
pub struct LargeFileEntry {
    pub path: String,
    pub name: String,
    pub size_bytes: u64,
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
    pub skipped_symlinks: u64,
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

/// Scans `$HOME` (never following symlinks, skipping `.local/share/Trash`) to find
/// files >= `min_bytes` and the top space-consuming top-level user directories.
pub fn analyze_large_files(
    home_dir: &Path,
    min_bytes: u64,
    max_files: usize,
    max_dirs: usize,
) -> LargeFilesReport {
    let mut report = LargeFilesReport::default();
    let Ok(canonical_home) = fs::canonicalize(home_dir) else {
        return report;
    };

    let Ok(top_entries) = fs::read_dir(&canonical_home) else {
        return report;
    };

    let trash_dir = canonical_home.join(".local/share/Trash");

    for entry in top_entries.flatten() {
        let path = entry.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            report.skipped_symlinks += 1;
            continue;
        }

        let name = entry.file_name().to_string_lossy().to_string();

        if meta.is_file() {
            report.scanned_files += 1;
            let len = meta.len();
            if len >= min_bytes {
                report.files.push(LargeFileEntry {
                    path: path.to_string_lossy().to_string(),
                    name,
                    size_bytes: len,
                    kind: classify_file_kind(&path).to_string(),
                });
            }
        } else if meta.is_dir() {
            let mut dir_bytes = 0u64;
            let mut dir_files = 0u64;
            walk_for_large(
                &path,
                &canonical_home,
                &trash_dir,
                min_bytes,
                &mut dir_bytes,
                &mut dir_files,
                &mut report,
            );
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

fn walk_for_large(
    dir: &Path,
    canonical_home: &Path,
    trash_dir: &Path,
    min_bytes: u64,
    dir_bytes: &mut u64,
    dir_files: &mut u64,
    report: &mut LargeFilesReport,
) {
    if dir == trash_dir {
        return;
    }

    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };

    for entry in entries.flatten() {
        let path: PathBuf = entry.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        let ft = meta.file_type();
        if ft.is_symlink() {
            report.skipped_symlinks += 1;
            continue;
        }
        if ft.is_dir() {
            if path == trash_dir {
                continue;
            }
            if let Ok(canon) = fs::canonicalize(&path) {
                if !canon.starts_with(canonical_home) {
                    report.skipped_symlinks += 1;
                    continue;
                }
            } else {
                continue;
            }
            walk_for_large(
                &path,
                canonical_home,
                trash_dir,
                min_bytes,
                dir_bytes,
                dir_files,
                report,
            );
        } else if ft.is_file() {
            let len = meta.len();
            *dir_bytes = dir_bytes.saturating_add(len);
            *dir_files += 1;
            report.scanned_files += 1;
            if len >= min_bytes {
                let name = entry.file_name().to_string_lossy().to_string();
                report.files.push(LargeFileEntry {
                    path: path.to_string_lossy().to_string(),
                    name,
                    size_bytes: len,
                    kind: classify_file_kind(&path).to_string(),
                });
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
                "{{\"path\":{},\"name\":{},\"size_bytes\":{},\"kind\":{}}}",
                escape_json(&f.path),
                escape_json(&f.name),
                f.size_bytes,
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
        "{{\"scanned_files\":{},\"skipped_symlinks\":{},\"files\":[{}],\"top_dirs\":[{}]}}",
        report.scanned_files,
        report.skipped_symlinks,
        files_json.join(","),
        dirs_json.join(",")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn finds_large_files_and_skips_symlinks_and_trash() {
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

        fs::write(downloads.join("movie.mp4"), vec![0u8; 4096]).unwrap();
        fs::write(downloads.join("small.txt"), vec![0u8; 100]).unwrap();
        fs::write(trash.join("trashed.iso"), vec![0u8; 8192]).unwrap();
        fs::write(external.join("outside.bin"), vec![0u8; 8192]).unwrap();
        symlink(&external, downloads.join("ext_link")).unwrap();

        let report = analyze_large_files(&fake_home, 1024, 50, 10);
        assert_eq!(report.files.len(), 1);
        assert_eq!(report.files[0].name, "movie.mp4");
        assert_eq!(report.files[0].kind, "video");
        assert_eq!(report.skipped_symlinks, 1);
        assert_eq!(report.top_dirs.len(), 1);
        assert_eq!(report.top_dirs[0].name, "Downloads");

        let _ = fs::remove_dir_all(&fake_home);
        let _ = fs::remove_dir_all(&external);
    }
}

//! FreeDesktop Trash Manager (`$HOME/.local/share/Trash`).
//!
//! Supports:
//! - Listing trashed files/folders with original path, deletion date, size, and `.trashinfo` validity.
//! - Single/multi restore with safe name collision resolution (never overwrites existing files).
//! - Single/multi permanent deletion and full Trash emptying (symlink-safe).
//! - Graceful handling of missing or corrupted `.trashinfo` metadata files.

use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::fs_guard::{validate_no_traversal, validate_target_root};
use crate::json_codec::{escape_json, json_string_array};

#[derive(Debug, Clone)]
pub struct TrashItem {
    pub name: String,
    pub original_path: String,
    pub deletion_date: String,
    pub size_bytes: u64,
    pub is_dir: bool,
    pub has_valid_info: bool,
}

#[derive(Debug, Clone, Default)]
pub struct TrashListReport {
    pub items: Vec<TrashItem>,
    pub total_bytes: u64,
    pub total_items: u64,
    pub errors: Vec<String>,
}

#[derive(Debug, Clone, Default)]
pub struct TrashOpReport {
    pub processed: u64,
    pub freed_bytes: u64,
    pub restored_paths: Vec<String>,
    pub errors: Vec<String>,
}

fn validate_single_name(name: &str) -> Result<(), String> {
    if name.is_empty() || name == "." || name == ".." || name.contains('/') || name.contains('\0') {
        return Err(format!("Invalid trash entry name: '{name}'"));
    }
    let p = Path::new(name);
    let mut comps = p.components();
    match (comps.next(), comps.next()) {
        (Some(Component::Normal(_)), None) => Ok(()),
        _ => Err(format!("Invalid trash entry name: '{name}'")),
    }
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex_str) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex_str, 16) {
                    out.push(val);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn parse_trashinfo(info_path: &Path) -> Option<(String, String)> {
    let content = fs::read_to_string(info_path).ok()?;
    let mut in_section = false;
    let mut orig_path: Option<String> = None;
    let mut del_date: Option<String> = None;

    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed == "[Trash Info]" {
            in_section = true;
            continue;
        }
        if !in_section {
            continue;
        }
        if let Some(p) = trimmed.strip_prefix("Path=") {
            let decoded = percent_decode(p.trim());
            if !decoded.is_empty() {
                orig_path = Some(decoded);
            }
        } else if let Some(d) = trimmed.strip_prefix("DeletionDate=") {
            del_date = Some(d.trim().to_string());
        }
    }

    let path = orig_path?;
    Some((path, del_date.unwrap_or_default()))
}

fn entry_size_no_symlinks(path: &Path) -> u64 {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return 0;
    };
    if meta.file_type().is_symlink() {
        return 0;
    }
    if meta.is_file() {
        return meta.len();
    }
    if !meta.is_dir() {
        return 0;
    }
    let mut total = 0u64;
    let mut stack = vec![path.to_path_buf()];
    while let Some(dir) = stack.pop() {
        if let Ok(rd) = fs::read_dir(&dir) {
            for entry in rd.flatten() {
                let p = entry.path();
                if let Ok(m) = fs::symlink_metadata(&p) {
                    if m.file_type().is_symlink() {
                        continue;
                    }
                    if m.is_file() {
                        total = total.saturating_add(m.len());
                    } else if m.is_dir() {
                        stack.push(p);
                    }
                }
            }
        }
    }
    total
}

fn remove_entry_safely(path: &Path) -> Result<(), String> {
    let meta = fs::symlink_metadata(path)
        .map_err(|e| format!("{}: {}", path.display(), e))?;
    if meta.file_type().is_symlink() || meta.is_file() {
        fs::remove_file(path).map_err(|e| format!("{}: {}", path.display(), e))
    } else if meta.is_dir() {
        // Recursive symlink-safe removal
        if let Ok(rd) = fs::read_dir(path) {
            for entry in rd.flatten() {
                remove_entry_safely(&entry.path())?;
            }
        }
        fs::remove_dir(path).map_err(|e| format!("{}: {}", path.display(), e))
    } else {
        Err(format!("Unsupported file type in trash: {}", path.display()))
    }
}

/// Lists all entries currently inside `$HOME/.local/share/Trash/files`.
pub fn list_trash_items(home_dir: &Path) -> TrashListReport {
    let mut report = TrashListReport::default();
    let trash_files = home_dir.join(".local/share/Trash/files");
    let trash_info = home_dir.join(".local/share/Trash/info");

    if !trash_files.exists() {
        return report;
    }

    let entries = match fs::read_dir(&trash_files) {
        Ok(rd) => rd,
        Err(e) => {
            report.errors.push(format!("{}: {e}", trash_files.display()));
            return report;
        }
    };

    for entry in entries.flatten() {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        let is_dir = meta.is_dir() && !meta.file_type().is_symlink();
        let size_bytes = entry_size_no_symlinks(&path);

        let info_file = trash_info.join(format!("{name}.trashinfo"));
        let (original_path, deletion_date, has_valid_info) = match parse_trashinfo(&info_file) {
            Some((orig, date)) => (orig, date, true),
            None => (String::new(), String::new(), false),
        };

        report.total_bytes = report.total_bytes.saturating_add(size_bytes);
        report.total_items += 1;
        report.items.push(TrashItem {
            name,
            original_path,
            deletion_date,
            size_bytes,
            is_dir,
            has_valid_info,
        });
    }

    report
        .items
        .sort_by(|a, b| b.deletion_date.cmp(&a.deletion_date).then_with(|| a.name.cmp(&b.name)));
    report
}

fn resolve_non_colliding_path(target: &Path) -> PathBuf {
    if !target.exists() {
        return target.to_path_buf();
    }
    let parent = target.parent().unwrap_or_else(|| Path::new("/"));
    let stem = target
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("restored");
    let ext = target.extension().and_then(|e| e.to_str());

    for n in 1..=9999u32 {
        let candidate_name = match ext {
            Some(e) if !e.is_empty() => format!("{stem} (restored {n}).{e}"),
            _ => format!("{stem} (restored {n})"),
        };
        let candidate = parent.join(candidate_name);
        if !candidate.exists() {
            return candidate;
        }
    }
    parent.join(format!("{stem}_restored_overflow"))
}

/// Restores selected trashed entries to their original paths, resolving name collisions safely.
pub fn restore_trash_items(home_dir: &Path, names: &[String]) -> TrashOpReport {
    let mut report = TrashOpReport::default();
    let trash_files = home_dir.join(".local/share/Trash/files");
    let trash_info = home_dir.join(".local/share/Trash/info");

    let Ok(canonical_home) = fs::canonicalize(home_dir) else {
        report
            .errors
            .push("Failed to resolve home directory".to_string());
        return report;
    };

    for name in names {
        if let Err(e) = validate_single_name(name) {
            report.errors.push(e);
            continue;
        }

        let src = trash_files.join(name);
        let info = trash_info.join(format!("{name}.trashinfo"));
        if !src.exists() {
            report.errors.push(format!("Trash item not found: {name}"));
            continue;
        }

        let Some((orig_str, _)) = parse_trashinfo(&info) else {
            report.errors.push(format!(
                "Cannot restore '{name}': missing or corrupted .trashinfo metadata"
            ));
            continue;
        };

        let raw_orig = PathBuf::from(&orig_str);
        let target_orig = if raw_orig.is_absolute() {
            raw_orig
        } else {
            canonical_home.join(raw_orig)
        };

        if let Err(e) = validate_no_traversal(&target_orig) {
            report.errors.push(format!("Rejected unsafe restore path for '{name}': {e}"));
            continue;
        }

        // Enforce restore stays inside user's home directory
        if !target_orig.starts_with(&canonical_home) {
            report.errors.push(format!(
                "Refusing to restore '{name}' outside home directory: {}",
                target_orig.display()
            ));
            continue;
        }

        if let Some(parent) = target_orig.parent() {
            if let Err(e) = fs::create_dir_all(parent) {
                report
                    .errors
                    .push(format!("Failed to create parent dir for '{name}': {e}"));
                continue;
            }
        }

        let final_dst = resolve_non_colliding_path(&target_orig);
        let size = entry_size_no_symlinks(&src);

        match fs::rename(&src, &final_dst) {
            Ok(()) => {
                let _ = fs::remove_file(&info);
                report.processed += 1;
                report.freed_bytes = report.freed_bytes.saturating_add(size);
                report
                    .restored_paths
                    .push(final_dst.to_string_lossy().to_string());
            }
            Err(e) => {
                report
                    .errors
                    .push(format!("Failed to restore '{name}': {e}"));
            }
        }
    }

    report
}

/// Permanently deletes selected items from Trash.
pub fn delete_trash_items_permanently(home_dir: &Path, names: &[String]) -> TrashOpReport {
    let mut report = TrashOpReport::default();
    let trash_files = home_dir.join(".local/share/Trash/files");
    let trash_info = home_dir.join(".local/share/Trash/info");

    if trash_files.exists() && validate_target_root(&trash_files, Some(home_dir)).is_err() {
        report
            .errors
            .push("Trash directory failed safety validation".to_string());
        return report;
    }

    for name in names {
        if let Err(e) = validate_single_name(name) {
            report.errors.push(e);
            continue;
        }

        let target = trash_files.join(name);
        let info = trash_info.join(format!("{name}.trashinfo"));
        let size = entry_size_no_symlinks(&target);

        if target.exists() || fs::symlink_metadata(&target).is_ok() {
            match remove_entry_safely(&target) {
                Ok(()) => {
                    let _ = fs::remove_file(&info);
                    report.processed += 1;
                    report.freed_bytes = report.freed_bytes.saturating_add(size);
                }
                Err(e) => report.errors.push(e),
            }
        } else if info.exists() {
            // Clean orphaned .trashinfo
            let _ = fs::remove_file(&info);
            report.processed += 1;
        }
    }

    report
}

/// Permanently empties the entire FreeDesktop Trash (`files/` and `info/`).
pub fn empty_trash(home_dir: &Path) -> TrashOpReport {
    let listed = list_trash_items(home_dir);
    let names: Vec<String> = listed.items.into_iter().map(|i| i.name).collect();
    let mut report = delete_trash_items_permanently(home_dir, &names);

    // Also remove any orphaned .trashinfo files
    let trash_info = home_dir.join(".local/share/Trash/info");
    if let Ok(rd) = fs::read_dir(&trash_info) {
        for entry in rd.flatten() {
            let p = entry.path();
            if p.extension().and_then(|e| e.to_str()) == Some("trashinfo") {
                let _ = fs::remove_file(&p);
            }
        }
    }
    report.errors.extend(listed.errors);
    report
}

pub fn trash_list_to_json(report: &TrashListReport) -> String {
    let items: Vec<String> = report
        .items
        .iter()
        .map(|i| {
            format!(
                "{{\"name\":{},\"original_path\":{},\"deletion_date\":{},\"size_bytes\":{},\"is_dir\":{},\"has_valid_info\":{}}}",
                escape_json(&i.name),
                escape_json(&i.original_path),
                escape_json(&i.deletion_date),
                i.size_bytes,
                i.is_dir,
                i.has_valid_info
            )
        })
        .collect();
    format!(
        "{{\"total_bytes\":{},\"total_items\":{},\"items\":[{}],\"errors\":{}}}",
        report.total_bytes,
        report.total_items,
        items.join(","),
        json_string_array(&report.errors)
    )
}

pub fn trash_op_to_json(report: &TrashOpReport) -> String {
    format!(
        "{{\"processed\":{},\"freed_bytes\":{},\"restored_paths\":{},\"errors\":{}}}",
        report.processed,
        report.freed_bytes,
        json_string_array(&report.restored_paths),
        json_string_array(&report.errors)
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fs_guard::move_file_to_trash;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_fake_home(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("purgekit_trashmgr_{label}_{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn lists_restores_with_collision_resolution_and_handles_broken_trashinfo() {
        let home = make_fake_home("restore");
        let docs = home.join("Documents");
        fs::create_dir_all(&docs).unwrap();
        let orig = docs.join("report.txt");
        fs::write(&orig, b"old version").unwrap();

        move_file_to_trash(&orig, &home).unwrap();

        // Create a colliding file at the original path
        fs::write(&orig, b"new version").unwrap();

        // Also plant a file in Trash with missing .trashinfo
        let orphan = home.join(".local/share/Trash/files/orphan.bin");
        fs::write(&orphan, b"12345").unwrap();

        let listed = list_trash_items(&home);
        assert_eq!(listed.total_items, 2);
        let rep_item = listed.items.iter().find(|i| i.name == "report.txt").unwrap();
        assert!(rep_item.has_valid_info);
        let orph_item = listed.items.iter().find(|i| i.name == "orphan.bin").unwrap();
        assert!(!orph_item.has_valid_info);

        // Restore both: report.txt resolves collision, orphan.bin reports error cleanly
        let op = restore_trash_items(
            &home,
            &["report.txt".to_string(), "orphan.bin".to_string()],
        );
        assert_eq!(op.processed, 1);
        assert_eq!(op.errors.len(), 1);
        assert_eq!(fs::read_to_string(&orig).unwrap(), "new version");
        assert!(docs.join("report (restored 1).txt").exists());
        assert_eq!(
            fs::read_to_string(docs.join("report (restored 1).txt")).unwrap(),
            "old version"
        );

        // Empty remaining trash
        let emptied = empty_trash(&home);
        assert_eq!(emptied.processed, 1);
        assert_eq!(list_trash_items(&home).total_items, 0);

        let _ = fs::remove_dir_all(&home);
    }

    #[test]
    fn rejects_traversal_in_trash_names() {
        let home = make_fake_home("trav");
        let op = delete_trash_items_permanently(&home, &["../etc/passwd".to_string()]);
        assert_eq!(op.processed, 0);
        assert_eq!(op.errors.len(), 1);
        let _ = fs::remove_dir_all(&home);
    }
}

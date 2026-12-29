//! PurgeKit Core Library
//!
//! Provides safe dry-run scanning, user-space cleaning, privileged system cleaning
//! (called exclusively by `purgekit-helper`), and running application detection.

pub mod catalog;
pub mod fs_guard;
pub mod json_codec;
pub mod proc_check;

use std::path::Path;
use std::process::Command;
use std::time::Duration;

use catalog::{catalog_items, find_item, resolve_user_paths, CleanerItem, CleanupAction};
use fs_guard::{process_directory, FsStats, GuardOptions};
use json_codec::{escape_json, json_str_slice_array, json_string_array};
use proc_check::detect_running_processes;

#[derive(Debug, Clone)]
pub struct ScanItemResult {
    pub id: String,
    pub category: String,
    pub risk: String,
    pub requires_admin: bool,
    pub default_selected: bool,
    pub bytes: u64,
    pub files: u64,
    pub skipped_symlinks: u64,
    pub running_processes: Vec<String>,
    pub errors: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct CleanItemResult {
    pub id: String,
    pub status: String, // "cleaned" | "skipped_running_app" | "rejected" | "error"
    pub freed_bytes: u64,
    pub deleted_files: u64,
    pub skipped_symlinks: u64,
    pub running_processes: Vec<String>,
    pub errors: Vec<String>,
}

/// Validates that an item ID only contains `[a-z0-9_]` and is non-empty (max 64 chars).
pub fn is_valid_item_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// Performs a strictly read-only (dry-run) scan of a single catalog item.
pub fn scan_item(item: &CleanerItem, home_dir: &Path) -> ScanItemResult {
    let running = detect_running_processes(item.watch_processes);
    let mut total = FsStats::default();

    match &item.action {
        CleanupAction::UserPaths {
            rel_globs,
            excluded_names,
        } => {
            let paths = resolve_user_paths(home_dir, rel_globs);
            let opts = GuardOptions {
                dry_run: true,
                preserve_root: true,
                allowed_extensions: None,
                excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                min_age: None,
                must_be_inside: Some(home_dir.to_path_buf()),
            };
            for path in paths {
                match process_directory(&path, &opts) {
                    Ok(s) => merge_stats(&mut total, s),
                    Err(e) => total.errors.push(e.to_string()),
                }
            }
        }
        CleanupAction::SystemPaths {
            abs_paths,
            allowed_extensions,
            excluded_names,
            min_age_secs,
        } => {
            let opts = GuardOptions {
                dry_run: true,
                preserve_root: true,
                allowed_extensions: allowed_extensions
                    .map(|slice| slice.iter().map(|s| s.to_string()).collect()),
                excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                min_age: min_age_secs.map(Duration::from_secs),
                must_be_inside: None,
            };
            for raw in *abs_paths {
                match process_directory(Path::new(raw), &opts) {
                    Ok(s) => merge_stats(&mut total, s),
                    Err(e) => total.errors.push(e.to_string()),
                }
            }
        }
        CleanupAction::JournaldVacuum { scan_path, .. } => {
            let opts = GuardOptions {
                dry_run: true,
                preserve_root: true,
                ..Default::default()
            };
            match process_directory(Path::new(scan_path), &opts) {
                Ok(s) => merge_stats(&mut total, s),
                Err(e) => total.errors.push(e.to_string()),
            }
        }
    }

    ScanItemResult {
        id: item.id.to_string(),
        category: item.category.as_str().to_string(),
        risk: item.risk.as_str().to_string(),
        requires_admin: item.requires_admin,
        default_selected: item.default_selected,
        bytes: total.bytes,
        files: total.files,
        skipped_symlinks: total.skipped_symlinks,
        running_processes: running,
        errors: total.errors,
    }
}

/// Scans all catalog items (or a filtered subset if `ids` is `Some`).
pub fn scan_catalog(home_dir: &Path, ids: Option<&[String]>) -> Vec<ScanItemResult> {
    let items = catalog_items();
    items
        .iter()
        .filter(|item| match ids {
            None => true,
            Some(filter) => filter.iter().any(|id| id == item.id),
        })
        .map(|item| scan_item(item, home_dir))
        .collect()
}

/// Cleans ONLY user-level items (never touches admin items).
/// Skips any item whose associated application is currently running to prevent corruption.
pub fn clean_user_items(home_dir: &Path, ids: &[String]) -> Vec<CleanItemResult> {
    let mut results = Vec::new();
    for id in ids {
        if !is_valid_item_id(id) {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Invalid item identifier".to_string()],
            });
            continue;
        }

        let Some(item) = find_item(id) else {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Unknown item identifier".to_string()],
            });
            continue;
        };

        if item.requires_admin {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Admin item must be cleaned via purgekit-helper".to_string()],
            });
            continue;
        }

        let running = detect_running_processes(item.watch_processes);
        if !running.is_empty() {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "skipped_running_app".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: running,
                errors: Vec::new(),
            });
            continue;
        }

        let mut total = FsStats::default();
        if let CleanupAction::UserPaths {
            rel_globs,
            excluded_names,
        } = &item.action
        {
            let paths = resolve_user_paths(home_dir, rel_globs);
            let opts = GuardOptions {
                dry_run: false,
                preserve_root: true,
                allowed_extensions: None,
                excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                min_age: None,
                must_be_inside: Some(home_dir.to_path_buf()),
            };
            for path in paths {
                match process_directory(&path, &opts) {
                    Ok(s) => merge_stats(&mut total, s),
                    Err(e) => total.errors.push(e.to_string()),
                }
            }
        }

        let status = if total.errors.is_empty() {
            "cleaned"
        } else {
            "error"
        };

        results.push(CleanItemResult {
            id: id.clone(),
            status: status.to_string(),
            freed_bytes: total.bytes,
            deleted_files: total.files,
            skipped_symlinks: total.skipped_symlinks,
            running_processes: Vec::new(),
            errors: total.errors,
        });
    }
    results
}

/// Cleans ONLY allowlisted admin-level items. Called exclusively by `purgekit-helper`.
pub fn clean_admin_items(ids: &[String]) -> Vec<CleanItemResult> {
    let mut results = Vec::new();
    for id in ids {
        if !is_valid_item_id(id) {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Invalid item identifier".to_string()],
            });
            continue;
        }

        let Some(item) = find_item(id) else {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Unknown item identifier".to_string()],
            });
            continue;
        };

        if !item.requires_admin {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "rejected".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: Vec::new(),
                errors: vec!["Refusing to clean user-level item as root".to_string()],
            });
            continue;
        }

        let running = detect_running_processes(item.watch_processes);
        if !running.is_empty() {
            results.push(CleanItemResult {
                id: id.clone(),
                status: "skipped_running_app".to_string(),
                freed_bytes: 0,
                deleted_files: 0,
                skipped_symlinks: 0,
                running_processes: running,
                errors: Vec::new(),
            });
            continue;
        }

        let mut total = FsStats::default();
        match &item.action {
            CleanupAction::SystemPaths {
                abs_paths,
                allowed_extensions,
                excluded_names,
                min_age_secs,
            } => {
                let opts = GuardOptions {
                    dry_run: false,
                    preserve_root: true,
                    allowed_extensions: allowed_extensions
                        .map(|slice| slice.iter().map(|s| s.to_string()).collect()),
                    excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                    min_age: min_age_secs.map(Duration::from_secs),
                    must_be_inside: None,
                };
                for raw in *abs_paths {
                    match process_directory(Path::new(raw), &opts) {
                        Ok(s) => merge_stats(&mut total, s),
                        Err(e) => total.errors.push(e.to_string()),
                    }
                }
            }
            CleanupAction::JournaldVacuum {
                scan_path,
                vacuum_time,
            } => {
                let before = process_directory(Path::new(scan_path), &GuardOptions::default())
                    .map(|s| s.bytes)
                    .unwrap_or(0);

                let cmd_res = Command::new("/usr/bin/journalctl")
                    .env_clear()
                    .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
                    .arg(format!("--vacuum-time={vacuum_time}"))
                    .output();

                match cmd_res {
                    Ok(output) if output.status.success() => {
                        let after =
                            process_directory(Path::new(scan_path), &GuardOptions::default())
                                .map(|s| s.bytes)
                                .unwrap_or(0);
                        total.bytes = before.saturating_sub(after);
                    }
                    Ok(output) => {
                        let stderr = String::from_utf8_lossy(&output.stderr);
                        total
                            .errors
                            .push(format!("journalctl failed: {}", stderr.trim()));
                    }
                    Err(e) => {
                        total.errors.push(format!("Failed to execute journalctl: {e}"));
                    }
                }
            }
            CleanupAction::UserPaths { .. } => {
                total
                    .errors
                    .push("UserPaths action is forbidden in admin cleaner".to_string());
            }
        }

        let status = if total.errors.is_empty() {
            "cleaned"
        } else {
            "error"
        };

        results.push(CleanItemResult {
            id: id.clone(),
            status: status.to_string(),
            freed_bytes: total.bytes,
            deleted_files: total.files,
            skipped_symlinks: total.skipped_symlinks,
            running_processes: Vec::new(),
            errors: total.errors,
        });
    }
    results
}

fn merge_stats(dst: &mut FsStats, src: FsStats) {
    dst.bytes += src.bytes;
    dst.files += src.files;
    dst.dirs += src.dirs;
    dst.skipped_symlinks += src.skipped_symlinks;
    dst.skipped_protected += src.skipped_protected;
    dst.errors.extend(src.errors);
}

pub fn catalog_to_json() -> String {
    let items: Vec<String> = catalog_items()
        .into_iter()
        .map(|item| {
            format!(
                "{{\"id\":{},\"category\":{},\"risk\":{},\"requires_admin\":{},\"default_selected\":{},\"watch_processes\":{}}}",
                escape_json(item.id),
                escape_json(item.category.as_str()),
                escape_json(item.risk.as_str()),
                item.requires_admin,
                item.default_selected,
                json_str_slice_array(item.watch_processes)
            )
        })
        .collect();
    format!("{{\"items\":[{}]}}", items.join(","))
}

pub fn scan_results_to_json(results: &[ScanItemResult]) -> String {
    let total_bytes: u64 = results.iter().map(|r| r.bytes).sum();
    let total_files: u64 = results.iter().map(|r| r.files).sum();
    let items: Vec<String> = results
        .iter()
        .map(|r| {
            format!(
                "{{\"id\":{},\"category\":{},\"risk\":{},\"requires_admin\":{},\"default_selected\":{},\"bytes\":{},\"files\":{},\"skipped_symlinks\":{},\"running_processes\":{},\"errors\":{}}}",
                escape_json(&r.id),
                escape_json(&r.category),
                escape_json(&r.risk),
                r.requires_admin,
                r.default_selected,
                r.bytes,
                r.files,
                r.skipped_symlinks,
                json_string_array(&r.running_processes),
                json_string_array(&r.errors)
            )
        })
        .collect();
    format!(
        "{{\"total_bytes\":{},\"total_files\":{},\"items\":[{}]}}",
        total_bytes,
        total_files,
        items.join(",")
    )
}

pub fn clean_results_to_json(results: &[CleanItemResult]) -> String {
    let freed_bytes: u64 = results.iter().map(|r| r.freed_bytes).sum();
    let deleted_files: u64 = results.iter().map(|r| r.deleted_files).sum();
    let items: Vec<String> = results
        .iter()
        .map(|r| {
            format!(
                "{{\"id\":{},\"status\":{},\"freed_bytes\":{},\"deleted_files\":{},\"skipped_symlinks\":{},\"running_processes\":{},\"errors\":{}}}",
                escape_json(&r.id),
                escape_json(&r.status),
                r.freed_bytes,
                r.deleted_files,
                r.skipped_symlinks,
                json_string_array(&r.running_processes),
                json_string_array(&r.errors)
            )
        })
        .collect();
    format!(
        "{{\"freed_bytes\":{},\"deleted_files\":{},\"items\":[{}]}}",
        freed_bytes,
        deleted_files,
        items.join(",")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn user_cleaner_rejects_admin_items() {
        let home = std::env::temp_dir();
        let res = clean_user_items(&home, &["apt_cache".to_string()]);
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].status, "rejected");
    }

    #[test]
    fn admin_cleaner_rejects_user_items() {
        let res = clean_admin_items(&["thumbnails".to_string()]);
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].status, "rejected");
    }

    #[test]
    fn rejects_invalid_ids() {
        assert!(!is_valid_item_id(""));
        assert!(!is_valid_item_id("../etc/passwd"));
        assert!(!is_valid_item_id("apt;rm -rf /"));
        assert!(is_valid_item_id("apt_cache"));
    }

    #[test]
    fn scan_and_clean_user_thumbnails_in_fake_home() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let fake_home = std::env::temp_dir().join(format!("purgekit_home_{nanos}"));
        let thumbs = fake_home.join(".cache/thumbnails/normal");
        fs::create_dir_all(&thumbs).unwrap();
        let f1 = thumbs.join("img1.png");
        fs::write(&f1, vec![0u8; 2048]).unwrap();

        let scanned = scan_catalog(&fake_home, Some(&["thumbnails".to_string()]));
        assert_eq!(scanned.len(), 1);
        assert_eq!(scanned[0].bytes, 2048);
        assert_eq!(scanned[0].files, 1);
        assert!(f1.exists());

        let cleaned = clean_user_items(&fake_home, &["thumbnails".to_string()]);
        assert_eq!(cleaned.len(), 1);
        assert_eq!(cleaned[0].status, "cleaned");
        assert_eq!(cleaned[0].freed_bytes, 2048);
        assert_eq!(cleaned[0].deleted_files, 1);
        assert!(!f1.exists());

        let _ = fs::remove_dir_all(&fake_home);
    }
}

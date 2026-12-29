//! PurgeKit Core Library
//!
//! Provides safe dry-run scanning, user-space cleaning (Trash or Permanent mode),
//! privileged system cleaning (called exclusively by `purgekit-helper`),
//! Large Files disk analysis, and running application detection.

pub mod catalog;
pub mod disk_health;
pub mod fs_guard;
pub mod json_codec;
pub mod large_files;
pub mod proc_check;
pub mod trash_manager;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

use catalog::{catalog_items, find_item, resolve_user_paths, CleanerItem, CleanupAction};
use fs_guard::{move_file_to_trash, process_directory, DeleteMode, FsStats, GuardOptions};
use json_codec::{escape_json, json_str_slice_array, json_string_array};
use proc_check::detect_running_processes;

const SAFE_PATH_ENV: &str = "/usr/sbin:/usr/bin:/sbin:/bin";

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

/// Parses `snap list --all` output and returns `(snap_name, revision)` pairs marked `disabled`.
pub fn parse_disabled_snap_revisions(stdout: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for line in stdout.lines().skip(1) {
        let cols: Vec<&str> = line.split_whitespace().collect();
        if cols.len() < 6 {
            continue;
        }
        let name = cols[0];
        let rev = cols[2];
        let notes = cols[5..].join(" ");
        let valid_name = !name.is_empty()
            && name
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
        let valid_rev = !rev.is_empty() && rev.bytes().all(|b| b.is_ascii_digit());
        if valid_name && valid_rev && notes.contains("disabled") {
            out.push((name.to_string(), rev.to_string()));
        }
    }
    out
}

fn scan_snap_disabled() -> FsStats {
    let mut stats = FsStats::default();
    let Ok(output) = Command::new("snap")
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["list", "--all"])
        .output()
    else {
        return stats;
    };
    if !output.status.success() {
        return stats;
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    for (name, rev) in parse_disabled_snap_revisions(&stdout) {
        stats.files += 1;
        let snap_file = PathBuf::from(format!("/var/lib/snapd/snaps/{name}_{rev}.snap"));
        if let Ok(meta) = fs::symlink_metadata(&snap_file) {
            if meta.is_file() {
                stats.bytes += meta.len();
            }
        }
    }
    stats
}

fn clean_snap_disabled() -> FsStats {
    let mut stats = FsStats::default();
    let Ok(output) = Command::new("snap")
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["list", "--all"])
        .output()
    else {
        return stats;
    };
    if !output.status.success() {
        return stats;
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    for (name, rev) in parse_disabled_snap_revisions(&stdout) {
        let snap_file = PathBuf::from(format!("/var/lib/snapd/snaps/{name}_{rev}.snap"));
        let est_size = fs::symlink_metadata(&snap_file)
            .map(|m| if m.is_file() { m.len() } else { 0 })
            .unwrap_or(0);

        let rm_out = Command::new("snap")
            .env_clear()
            .env("PATH", SAFE_PATH_ENV)
            .args(["remove", &name, &format!("--revision={rev}")])
            .output();
        match rm_out {
            Ok(o) if o.status.success() => {
                stats.files += 1;
                stats.bytes += est_size;
            }
            Ok(o) => {
                let err = String::from_utf8_lossy(&o.stderr);
                stats
                    .errors
                    .push(format!("snap remove {name} (rev {rev}): {}", err.trim()));
            }
            Err(e) => stats
                .errors
                .push(format!("Failed to execute snap remove: {e}")),
        }
    }
    stats
}

/// Counts unused Flatpak runtimes via dry-run `flatpak uninstall --unused --assumeno`.
fn scan_flatpak_unused() -> FsStats {
    let mut stats = FsStats::default();
    let Ok(output) = Command::new("flatpak")
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["uninstall", "--unused", "--assumeno"])
        .output()
    else {
        return stats;
    };
    let stdout = String::from_utf8_lossy(&output.stdout);
    for line in stdout.lines() {
        let trimmed = line.trim();
        // Flatpak prints numbered lines like "1.  org.freedesktop.Platform ..."
        if let Some((prefix, _)) = trimmed.split_once('.') {
            if !prefix.is_empty() && prefix.bytes().all(|b| b.is_ascii_digit()) {
                stats.files += 1;
            }
        }
    }
    stats
}

fn clean_flatpak_unused() -> FsStats {
    let mut stats = FsStats::default();
    let before = scan_flatpak_unused();
    if before.files == 0 {
        return stats;
    }
    let out = Command::new("flatpak")
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["uninstall", "--unused", "-y", "--noninteractive"])
        .output();
    match out {
        Ok(o) if o.status.success() => {
            stats.files = before.files;
        }
        Ok(o) => {
            let err = String::from_utf8_lossy(&o.stderr);
            stats
                .errors
                .push(format!("flatpak uninstall --unused: {}", err.trim()));
        }
        Err(e) => stats
            .errors
            .push(format!("Failed to execute flatpak: {e}")),
    }
    stats
}

fn is_executable_in_path(cmd: &str) -> bool {
    let clean = cmd.trim().trim_matches('"').trim_matches('\'');
    if clean.is_empty() {
        return true;
    }
    let p = Path::new(clean);
    if p.is_absolute() {
        return p.exists();
    }
    if let Ok(path_env) = std::env::var("PATH") {
        for dir in path_env.split(':') {
            if Path::new(dir).join(clean).exists() {
                return true;
            }
        }
    }
    false
}

/// Scans (or cleans) broken user `.desktop` files whose `Exec=` target no longer exists
/// and empty subdirectories under `$HOME/.cache`.
fn process_broken_desktop_and_empty_caches(
    home_dir: &Path,
    dry_run: bool,
    delete_mode: DeleteMode,
) -> FsStats {
    let mut stats = FsStats::default();

    // 1. Check ~/.local/share/applications/*.desktop
    let apps_dir = home_dir.join(".local/share/applications");
    if let Ok(entries) = fs::read_dir(&apps_dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                stats.skipped_symlinks += 1;
                continue;
            }
            if !meta.is_file() || path.extension().and_then(|e| e.to_str()) != Some("desktop") {
                continue;
            }
            let Ok(content) = fs::read_to_string(&path) else {
                continue;
            };
            let exec_line = content
                .lines()
                .find(|l| l.starts_with("Exec="))
                .and_then(|l| l.strip_prefix("Exec="));
            if let Some(exec_val) = exec_line {
                // First token is the executable (skip `env` wrapper)
                let mut tokens = exec_val.split_whitespace();
                let mut first = tokens.next().unwrap_or("");
                if first == "env" {
                    for tok in tokens {
                        if !tok.contains('=') {
                            first = tok;
                            break;
                        }
                    }
                }
                if !is_executable_in_path(first) {
                    let len = meta.len();
                    if dry_run {
                        stats.files += 1;
                        stats.bytes += len;
                    } else {
                        let res = match delete_mode {
                            DeleteMode::Trash => move_file_to_trash(&path, home_dir)
                                .map(|_| ())
                                .map_err(|e| e.to_string()),
                            DeleteMode::Permanent => fs::remove_file(&path)
                                .map_err(|e| format!("{}: {}", path.display(), e)),
                        };
                        match res {
                            Ok(()) => {
                                stats.files += 1;
                                stats.bytes += len;
                            }
                            Err(e) => stats.errors.push(e),
                        }
                    }
                }
            }
        }
    }

    // 2. Check top-level empty directories inside ~/.cache
    let cache_dir = home_dir.join(".cache");
    if let Ok(entries) = fs::read_dir(&cache_dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                stats.skipped_symlinks += 1;
                continue;
            }
            if meta.is_dir() {
                if let Ok(mut sub) = fs::read_dir(&path) {
                    if sub.next().is_none() && (dry_run || fs::remove_dir(&path).is_ok()) {
                        stats.dirs += 1;
                        stats.files += 1;
                    }
                }
            }
        }
    }

    stats
}

/// Performs a strictly read-only (dry-run) scan of a single catalog item.
pub fn scan_item(item: &CleanerItem, home_dir: &Path) -> ScanItemResult {
    let running = detect_running_processes(item.watch_processes);
    let mut total = FsStats::default();

    match &item.action {
        CleanupAction::UserPaths {
            rel_globs,
            excluded_names,
            ..
        } => {
            let paths = resolve_user_paths(home_dir, rel_globs);
            let opts = GuardOptions {
                dry_run: true,
                preserve_root: true,
                allowed_extensions: None,
                excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                min_age: None,
                must_be_inside: Some(home_dir.to_path_buf()),
                delete_mode: DeleteMode::Permanent,
                trash_home: None,
                ..Default::default()
            };
            for path in paths {
                match process_directory(&path, &opts) {
                    Ok(s) => merge_stats(&mut total, s),
                    Err(e) => total.errors.push(e.to_string()),
                }
            }
        }
        CleanupAction::BrokenDesktopAndEmptyCaches => {
            merge_stats(
                &mut total,
                process_broken_desktop_and_empty_caches(home_dir, true, DeleteMode::Trash),
            );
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
                delete_mode: DeleteMode::Permanent,
                trash_home: None,
                ..Default::default()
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
        CleanupAction::FlatpakUnusedRuntimes => {
            merge_stats(&mut total, scan_flatpak_unused());
        }
        CleanupAction::SnapDisabledRevisions => {
            merge_stats(&mut total, scan_snap_disabled());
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

/// Cleans ONLY user-level items (never touches admin items) with the requested `DeleteMode`.
/// Skips any item whose associated application is currently running to prevent corruption.
pub fn clean_user_items(
    home_dir: &Path,
    ids: &[String],
    delete_mode: DeleteMode,
) -> Vec<CleanItemResult> {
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
        match &item.action {
            CleanupAction::UserPaths {
                rel_globs,
                excluded_names,
                always_permanent,
            } => {
                let effective_mode = if *always_permanent {
                    DeleteMode::Permanent
                } else {
                    delete_mode
                };
                let paths = resolve_user_paths(home_dir, rel_globs);
                let opts = GuardOptions {
                    dry_run: false,
                    preserve_root: true,
                    allowed_extensions: None,
                    excluded_names: excluded_names.iter().map(|s| s.to_string()).collect(),
                    min_age: None,
                    must_be_inside: Some(home_dir.to_path_buf()),
                    delete_mode: effective_mode,
                    trash_home: Some(home_dir.to_path_buf()),
                    ..Default::default()
                };
                for path in paths {
                    match process_directory(&path, &opts) {
                        Ok(s) => merge_stats(&mut total, s),
                        Err(e) => total.errors.push(e.to_string()),
                    }
                }
            }
            CleanupAction::BrokenDesktopAndEmptyCaches => {
                merge_stats(
                    &mut total,
                    process_broken_desktop_and_empty_caches(home_dir, false, delete_mode),
                );
            }
            _ => {
                total
                    .errors
                    .push("Unsupported action in user cleaner".to_string());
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
                    delete_mode: DeleteMode::Permanent,
                    trash_home: None,
                    ..Default::default()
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
                    .env("PATH", SAFE_PATH_ENV)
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
            CleanupAction::FlatpakUnusedRuntimes => {
                merge_stats(&mut total, clean_flatpak_unused());
            }
            CleanupAction::SnapDisabledRevisions => {
                merge_stats(&mut total, clean_snap_disabled());
            }
            CleanupAction::UserPaths { .. } | CleanupAction::BrokenDesktopAndEmptyCaches => {
                total
                    .errors
                    .push("User action is forbidden in admin cleaner".to_string());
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
    dst.skipped_hardlinks += src.skipped_hardlinks;
    dst.skipped_mounts += src.skipped_mounts;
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
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn user_cleaner_rejects_admin_items() {
        let home = std::env::temp_dir();
        let res = clean_user_items(&home, &["apt_cache".to_string()], DeleteMode::Trash);
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].status, "rejected");
    }

    #[test]
    fn rejects_unknown_and_malformed_catalog_ids() {
        let home = std::env::temp_dir();
        let u = clean_user_items(
            &home,
            &["../etc/passwd".to_string(), "nonexistent_item".to_string()],
            DeleteMode::Trash,
        );
        assert_eq!(u.len(), 2);
        assert!(u.iter().all(|r| r.status == "rejected"));

        let a = clean_admin_items(&["bad;id".to_string(), "does_not_exist".to_string()]);
        assert_eq!(a.len(), 2);
        assert!(a.iter().all(|r| r.status == "rejected"));
    }

    #[test]
    fn admin_cleaner_rejects_user_items() {
        let res = clean_admin_items(&["thumbnails".to_string()]);
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].status, "rejected");
    }

    #[test]
    fn parses_disabled_snap_revisions_safely() {
        let sample = "\
Name       Version   Rev   Tracking       Publisher   Notes
firefox    125.0     4173  latest/stable  mozilla**   -
firefox    124.0     4090  latest/stable  mozilla**   disabled
core22     20240111  1122  latest/stable  canonical** disabled
bad;name   1.0       99    latest/stable  evil        disabled
";
        let parsed = parse_disabled_snap_revisions(sample);
        assert_eq!(
            parsed,
            vec![
                ("firefox".to_string(), "4090".to_string()),
                ("core22".to_string(), "1122".to_string()),
            ]
        );
    }

    #[test]
    fn detects_and_cleans_broken_desktop_and_empty_cache_dirs() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let fake_home = std::env::temp_dir().join(format!("purgekit_broken_{nanos}"));
        let apps = fake_home.join(".local/share/applications");
        let empty_cache = fake_home.join(".cache/stale_empty_app");
        fs::create_dir_all(&apps).unwrap();
        fs::create_dir_all(&empty_cache).unwrap();

        let broken = apps.join("ghost.desktop");
        fs::write(
            &broken,
            "[Desktop Entry]\nName=Ghost\nExec=/nonexistent/bin/ghost-app\n",
        )
        .unwrap();

        let scanned = scan_catalog(&fake_home, Some(&["broken_desktop_entries".to_string()]));
        assert_eq!(scanned[0].files, 2); // 1 broken .desktop + 1 empty cache dir

        let cleaned = clean_user_items(
            &fake_home,
            &["broken_desktop_entries".to_string()],
            DeleteMode::Trash,
        );
        assert_eq!(cleaned[0].status, "cleaned");
        assert!(!broken.exists());
        assert!(!empty_cache.exists());

        let _ = fs::remove_dir_all(&fake_home);
    }

    #[test]
    fn scan_and_clean_user_thumbnails_in_trash_mode() {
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

        let cleaned = clean_user_items(&fake_home, &["thumbnails".to_string()], DeleteMode::Trash);
        assert_eq!(cleaned.len(), 1);
        assert_eq!(cleaned[0].status, "cleaned");
        assert_eq!(cleaned[0].freed_bytes, 2048);
        assert!(!f1.exists());
        assert!(fake_home.join(".local/share/Trash/files/img1.png").exists());

        let _ = fs::remove_dir_all(&fake_home);
    }
}

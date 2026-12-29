//! Symlink-safe, TOCTOU-hardened, path-traversal-resistant filesystem scanning,
//! deletion, and FreeDesktop Trash implementation.
//!
//! Security invariants:
//! 1. Never follow symlinks (`symlink_metadata` + `O_NOFOLLOW` descriptor verification).
//! 2. Compare `(st_dev, st_ino)` between `lstat` and `fstat(fd)` to mitigate TOCTOU races.
//! 3. Enforce single-filesystem boundary (`st_dev == root_dev`) to never cross mount/bind-mount points.
//! 4. Skip hardlinked files (`st_nlink > 1`) when `skip_hardlinks` is enabled (always on for `/tmp` & `/var/tmp`).
//! 5. Reject any path containing `..` (`Component::ParentDir`).
//! 6. Reject critical OS roots (`/`, `/etc`, `/usr`, `/var`, etc.) unconditionally.
//! 7. Enforce containment inside an allowed base directory (e.g. `$HOME` for user items).
//! 8. Never remove sockets, FIFOs, or device nodes; always surface permission/I/O errors.

use std::fs::{self, OpenOptions};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Linux `O_NOFOLLOW` flag (0x20000 on x86_64/arm64 Linux; standard POSIX/Linux value).
#[cfg(any(target_arch = "x86_64", target_arch = "x86", target_arch = "riscv64"))]
const O_NOFOLLOW: i32 = 0x20000;
#[cfg(target_arch = "aarch64")]
const O_NOFOLLOW: i32 = 0x10000;
#[cfg(not(any(
    target_arch = "x86_64",
    target_arch = "x86",
    target_arch = "riscv64",
    target_arch = "aarch64"
)))]
const O_NOFOLLOW: i32 = 0x20000;

/// Critical directories that must never be passed as a deletion root.
const FORBIDDEN_ROOTS: &[&str] = &[
    "/",
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/home",
    "/lib",
    "/lib32",
    "/lib64",
    "/media",
    "/mnt",
    "/opt",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/srv",
    "/sys",
    "/usr",
    "/var",
    "/var/lib",
    "/var/log",
    "/var/cache",
    "/var/spool",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeleteMode {
    /// Move user files to `~/.local/share/Trash` (reversible).
    Trash,
    /// Permanently unlink files.
    Permanent,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FsStats {
    pub bytes: u64,
    pub files: u64,
    pub dirs: u64,
    pub skipped_symlinks: u64,
    pub skipped_hardlinks: u64,
    pub skipped_mounts: u64,
    pub skipped_protected: u64,
    pub errors: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct GuardOptions {
    /// If true, only count bytes/files without removing anything.
    pub dry_run: bool,
    /// Preserve the root directory itself, only removing contents inside it.
    pub preserve_root: bool,
    /// If set, only match files whose extension (lowercase, without dot) is in this list.
    pub allowed_extensions: Option<Vec<String>>,
    /// Names (exact match or prefix ending with `*`) to never touch.
    pub excluded_names: Vec<String>,
    /// If set, only touch files older than this duration (based on mtime).
    pub min_age: Option<Duration>,
    /// Optional base directory that the canonicalized target must stay strictly inside.
    pub must_be_inside: Option<PathBuf>,
    /// Deletion strategy (Permanent or Trash when `trash_home` is set).
    pub delete_mode: DeleteMode,
    /// Home directory containing `.local/share/Trash` when `delete_mode == DeleteMode::Trash`.
    pub trash_home: Option<PathBuf>,
    /// If true, skip files with link count > 1 (protects against hardlink attacks in shared dirs).
    pub skip_hardlinks: bool,
    /// If true, never cross into a different filesystem/mount (`st_dev != root_dev`).
    pub stay_on_same_filesystem: bool,
}

impl Default for GuardOptions {
    fn default() -> Self {
        Self {
            dry_run: true,
            preserve_root: true,
            allowed_extensions: None,
            excluded_names: Vec::new(),
            min_age: None,
            must_be_inside: None,
            delete_mode: DeleteMode::Permanent,
            trash_home: None,
            skip_hardlinks: true,
            stay_on_same_filesystem: true,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GuardError {
    PathTraversal(String),
    SymlinkTarget(String),
    ForbiddenRoot(String),
    OutsideAllowedBase { target: String, base: String },
    ToctouMismatch(String),
    Io(String),
}

impl std::fmt::Display for GuardError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            GuardError::PathTraversal(p) => write!(f, "Path traversal rejected: {p}"),
            GuardError::SymlinkTarget(p) => write!(f, "Symlink target rejected: {p}"),
            GuardError::ForbiddenRoot(p) => write!(f, "Forbidden root path rejected: {p}"),
            GuardError::OutsideAllowedBase { target, base } => {
                write!(f, "Target '{target}' is outside allowed base '{base}'")
            }
            GuardError::ToctouMismatch(p) => {
                write!(f, "TOCTOU file identity mismatch rejected: {p}")
            }
            GuardError::Io(e) => write!(f, "I/O error: {e}"),
        }
    }
}

impl std::error::Error for GuardError {}

/// Rejects paths containing `..` components.
pub fn validate_no_traversal(path: &Path) -> Result<(), GuardError> {
    for comp in path.components() {
        if matches!(comp, Component::ParentDir) {
            return Err(GuardError::PathTraversal(path.display().to_string()));
        }
    }
    Ok(())
}

/// Checks whether a child device ID stays within the root filesystem boundary.
pub fn is_same_filesystem(root_dev: u64, child_dev: u64) -> bool {
    root_dev == child_dev
}

/// Opens a regular file with `O_NOFOLLOW` and verifies via `fstat(fd)` that `(st_dev, st_ino)`
/// matches the expected `lstat` metadata (mitigates TOCTOU symlink-swap races).
fn verify_file_identity_nofollow(path: &Path, expected_meta: &fs::Metadata) -> Result<(), GuardError> {
    let opened = OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW)
        .open(path)
        .map_err(|e| GuardError::Io(format!("O_NOFOLLOW open failed for {}: {e}", path.display())))?;

    let fd_meta = opened
        .metadata()
        .map_err(|e| GuardError::Io(format!("fstat failed for {}: {e}", path.display())))?;

    if !fd_meta.is_file()
        || fd_meta.dev() != expected_meta.dev()
        || fd_meta.ino() != expected_meta.ino()
    {
        return Err(GuardError::ToctouMismatch(path.display().to_string()));
    }
    Ok(())
}

/// Validates that `target` is safe to operate on:
/// - Contains no `..`
/// - Is not itself a symlink
/// - Canonicalizes to a path not in `FORBIDDEN_ROOTS`
/// - If `must_be_inside` is provided, canonical target is strictly a descendant of canonical base
pub fn validate_target_root(
    target: &Path,
    must_be_inside: Option<&Path>,
) -> Result<PathBuf, GuardError> {
    validate_no_traversal(target)?;

    let meta = fs::symlink_metadata(target)
        .map_err(|e| GuardError::Io(format!("{}: {}", target.display(), e)))?;
    if meta.file_type().is_symlink() {
        return Err(GuardError::SymlinkTarget(target.display().to_string()));
    }

    let canonical = fs::canonicalize(target)
        .map_err(|e| GuardError::Io(format!("{}: {}", target.display(), e)))?;

    let canonical_str = canonical.to_string_lossy();
    if FORBIDDEN_ROOTS.iter().any(|&r| canonical_str == r) {
        return Err(GuardError::ForbiddenRoot(canonical_str.into_owned()));
    }

    if let Some(base) = must_be_inside {
        validate_no_traversal(base)?;
        let canonical_base = fs::canonicalize(base)
            .map_err(|e| GuardError::Io(format!("{}: {}", base.display(), e)))?;
        if !canonical.starts_with(&canonical_base) || canonical == canonical_base {
            return Err(GuardError::OutsideAllowedBase {
                target: canonical.display().to_string(),
                base: canonical_base.display().to_string(),
            });
        }
    }

    Ok(canonical)
}

fn percent_encode_path(path: &str) -> String {
    let mut out = String::with_capacity(path.len());
    for b in path.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'/' | b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{:02X}", b));
        }
    }
    out
}

/// Formats a Unix timestamp (seconds since 1970-01-01 UTC) as ISO-8601 `YYYY-MM-DDTHH:MM:SS`
/// using Howard Hinnant's civil-from-days algorithm (zero external dependencies).
fn format_utc_timestamp(unix_secs: u64) -> String {
    let days = (unix_secs / 86_400) as i64;
    let secs_of_day = unix_secs % 86_400;
    let hour = secs_of_day / 3_600;
    let minute = (secs_of_day % 3_600) / 60;
    let second = secs_of_day % 60;

    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = if month <= 2 { y + 1 } else { y };

    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}")
}

/// Moves a single regular file safely into FreeDesktop Trash (`$HOME/.local/share/Trash`).
/// Refuses symlinks, directories, traversal paths, files already in Trash, or files outside `home_dir`.
pub fn move_file_to_trash(file_path: &Path, home_dir: &Path) -> Result<u64, GuardError> {
    let canonical = validate_target_root(file_path, Some(home_dir))?;
    let meta = fs::symlink_metadata(&canonical)
        .map_err(|e| GuardError::Io(format!("{}: {}", canonical.display(), e)))?;

    if meta.file_type().is_symlink() {
        return Err(GuardError::SymlinkTarget(canonical.display().to_string()));
    }
    if !meta.is_file() {
        return Err(GuardError::Io(format!(
            "Not a regular file: {}",
            canonical.display()
        )));
    }
    verify_file_identity_nofollow(&canonical, &meta)?;

    let trash_root = home_dir.join(".local/share/Trash");
    if let Ok(canon_trash) = fs::canonicalize(&trash_root) {
        if canonical.starts_with(&canon_trash) {
            return Err(GuardError::Io(format!(
                "File is already inside Trash: {}",
                canonical.display()
            )));
        }
    }

    let trash_files = trash_root.join("files");
    let trash_info = trash_root.join("info");
    fs::create_dir_all(&trash_files)
        .map_err(|e| GuardError::Io(format!("create trash files dir: {e}")))?;
    fs::create_dir_all(&trash_info)
        .map_err(|e| GuardError::Io(format!("create trash info dir: {e}")))?;

    let base_name = canonical
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("file");

    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();

    let mut candidate_name = base_name.to_string();
    let mut counter = 1u32;
    while trash_files.join(&candidate_name).exists()
        || trash_info
            .join(format!("{candidate_name}.trashinfo"))
            .exists()
    {
        candidate_name = format!("{base_name}.{stamp}.{counter}");
        counter += 1;
    }

    let dst_file = trash_files.join(&candidate_name);
    let dst_info = trash_info.join(format!("{candidate_name}.trashinfo"));

    let encoded_orig = percent_encode_path(&canonical.to_string_lossy());
    let deletion_date = format_utc_timestamp(stamp);
    let info_content = format!(
        "[Trash Info]\nPath={encoded_orig}\nDeletionDate={deletion_date}\n"
    );
    fs::write(&dst_info, info_content)
        .map_err(|e| GuardError::Io(format!("write trashinfo: {e}")))?;

    let size = meta.len();
    if let Err(_rename_err) = fs::rename(&canonical, &dst_file) {
        if let Err(copy_err) = fs::copy(&canonical, &dst_file) {
            let _ = fs::remove_file(&dst_info);
            return Err(GuardError::Io(format!("trash copy failed: {copy_err}")));
        }
        if let Err(rm_err) = fs::remove_file(&canonical) {
            let _ = fs::remove_file(&dst_file);
            let _ = fs::remove_file(&dst_info);
            return Err(GuardError::Io(format!("trash unlink failed: {rm_err}")));
        }
    }

    Ok(size)
}

fn is_excluded(name: &str, patterns: &[String]) -> bool {
    for pat in patterns {
        if let Some(prefix) = pat.strip_suffix('*') {
            if name.starts_with(prefix) {
                return true;
            }
        } else if name == pat {
            return true;
        }
    }
    false
}

fn matches_extension(path: &Path, allowed: &Option<Vec<String>>) -> bool {
    let Some(exts) = allowed else {
        return true;
    };
    let Some(ext) = path.extension().and_then(|e| e.to_str()) else {
        return false;
    };
    let lower = ext.to_ascii_lowercase();
    exts.iter().any(|e| e == &lower)
}

fn is_old_enough(meta: &fs::Metadata, min_age: Option<Duration>) -> bool {
    let Some(min_age) = min_age else {
        return true;
    };
    let Ok(modified) = meta.modified() else {
        return false;
    };
    match SystemTime::now().duration_since(modified) {
        Ok(age) => age >= min_age,
        Err(_) => false, // Future mtime -> do not delete
    }
}

fn remove_or_trash_file(
    path: &Path,
    expected_meta: &fs::Metadata,
    options: &GuardOptions,
) -> Result<(), String> {
    // Re-verify with O_NOFOLLOW + fstat(dev, ino) right before unlinking/moving
    verify_file_identity_nofollow(path, expected_meta).map_err(|e| e.to_string())?;

    match options.delete_mode {
        DeleteMode::Trash => {
            if let Some(ref home) = options.trash_home {
                move_file_to_trash(path, home)
                    .map(|_| ())
                    .map_err(|e| e.to_string())
            } else {
                fs::remove_file(path).map_err(|e| format!("{}: {}", path.display(), e))
            }
        }
        DeleteMode::Permanent => {
            fs::remove_file(path).map_err(|e| format!("{}: {}", path.display(), e))
        }
    }
}

/// Safely scans or cleans a target directory or file according to `options`.
/// If the target does not exist, returns empty `FsStats` without error.
pub fn process_directory(target: &Path, options: &GuardOptions) -> Result<FsStats, GuardError> {
    validate_no_traversal(target)?;
    if !target.exists() {
        if let Ok(meta) = fs::symlink_metadata(target) {
            if meta.file_type().is_symlink() {
                return Err(GuardError::SymlinkTarget(target.display().to_string()));
            }
        }
        return Ok(FsStats::default());
    }

    let canonical_root = validate_target_root(target, options.must_be_inside.as_deref())?;
    let mut stats = FsStats::default();

    let root_meta = fs::symlink_metadata(&canonical_root)
        .map_err(|e| GuardError::Io(format!("{}: {}", canonical_root.display(), e)))?;
    let root_dev = root_meta.dev();

    if root_meta.is_file() {
        if options.skip_hardlinks && root_meta.nlink() > 1 {
            stats.skipped_hardlinks += 1;
            return Ok(stats);
        }
        if matches_extension(&canonical_root, &options.allowed_extensions)
            && is_old_enough(&root_meta, options.min_age)
        {
            if options.dry_run {
                stats.bytes += root_meta.len();
                stats.files += 1;
            } else {
                match remove_or_trash_file(&canonical_root, &root_meta, options) {
                    Ok(()) => {
                        stats.bytes += root_meta.len();
                        stats.files += 1;
                    }
                    Err(e) => stats.errors.push(e),
                }
            }
        }
        return Ok(stats);
    }

    if !root_meta.is_dir() {
        stats.skipped_protected += 1;
        return Ok(stats);
    }

    walk_dir(&canonical_root, &canonical_root, root_dev, options, &mut stats);

    if !options.dry_run && !options.preserve_root {
        let _ = fs::remove_dir(&canonical_root);
    }

    Ok(stats)
}

fn walk_dir(
    dir: &Path,
    canonical_root: &Path,
    root_dev: u64,
    options: &GuardOptions,
    stats: &mut FsStats,
) {
    let entries = match fs::read_dir(dir) {
        Ok(rd) => rd,
        Err(e) => {
            stats.skipped_protected += 1;
            stats.errors.push(format!("{}: {}", dir.display(), e));
            return;
        }
    };

    for entry_res in entries {
        let entry = match entry_res {
            Ok(e) => e,
            Err(e) => {
                stats.errors.push(format!("{}: {}", dir.display(), e));
                continue;
            }
        };

        let name_os = entry.file_name();
        let name = name_os.to_string_lossy();
        if is_excluded(&name, &options.excluded_names) {
            stats.skipped_protected += 1;
            continue;
        }

        let path = entry.path();
        let meta = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(e) => {
                stats.errors.push(format!("{}: {}", path.display(), e));
                continue;
            }
        };

        let ft = meta.file_type();

        // 1. CRITICAL: Never follow symlinks!
        if ft.is_symlink() {
            stats.skipped_symlinks += 1;
            continue;
        }

        // 2. CRITICAL: Never cross mount point / bind mount boundaries!
        if options.stay_on_same_filesystem && !is_same_filesystem(root_dev, meta.dev()) {
            stats.skipped_mounts += 1;
            stats.skipped_protected += 1;
            continue;
        }

        if ft.is_dir() {
            // Verify directory containment before descending
            if let Ok(canon_child) = fs::canonicalize(&path) {
                if !canon_child.starts_with(canonical_root) {
                    stats.skipped_symlinks += 1;
                    continue;
                }
            } else {
                stats.skipped_protected += 1;
                stats
                    .errors
                    .push(format!("{}: failed to canonicalize directory", path.display()));
                continue;
            }

            walk_dir(&path, canonical_root, root_dev, options, stats);
            stats.dirs += 1;

            if !options.dry_run && options.allowed_extensions.is_none() && options.min_age.is_none()
            {
                let _ = fs::remove_dir(&path);
            }
        } else if ft.is_file() {
            // 3. Hardlink protection (essential in /tmp, /var/tmp and shared caches)
            if options.skip_hardlinks && meta.nlink() > 1 {
                stats.skipped_hardlinks += 1;
                stats.skipped_protected += 1;
                continue;
            }
            if !matches_extension(&path, &options.allowed_extensions) {
                stats.skipped_protected += 1;
                continue;
            }
            if !is_old_enough(&meta, options.min_age) {
                stats.skipped_protected += 1;
                continue;
            }

            let len = meta.len();
            if options.dry_run {
                stats.bytes += len;
                stats.files += 1;
            } else {
                match remove_or_trash_file(&path, &meta, options) {
                    Ok(()) => {
                        stats.bytes += len;
                        stats.files += 1;
                    }
                    Err(e) => {
                        stats.errors.push(e);
                    }
                }
            }
        } else {
            // Sockets, FIFOs, device nodes: never touch.
            stats.skipped_protected += 1;
        }
    }
}

/// Expands a simple glob pattern like `/home/user/.cache/mozilla/firefox/*/cache2`.
/// Only expands `*` segments safely without following symlinks.
pub fn expand_safe_glob(pattern: &Path) -> Vec<PathBuf> {
    let mut current = vec![PathBuf::new()];

    for comp in pattern.components() {
        match comp {
            Component::RootDir => {
                for p in &mut current {
                    p.push("/");
                }
            }
            Component::Normal(seg) if seg == "*" => {
                let mut next = Vec::new();
                for base in &current {
                    if let Ok(rd) = fs::read_dir(base) {
                        for entry in rd.flatten() {
                            let ep = entry.path();
                            if let Ok(meta) = fs::symlink_metadata(&ep) {
                                if meta.file_type().is_dir() && !meta.file_type().is_symlink() {
                                    next.push(ep);
                                }
                            }
                        }
                    }
                }
                current = next;
            }
            Component::Normal(seg) => {
                for p in &mut current {
                    p.push(seg);
                }
            }
            Component::CurDir => {}
            Component::ParentDir | Component::Prefix(_) => {
                return Vec::new();
            }
        }
    }

    current.into_iter().filter(|p| p.exists()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("purgekit_test_{label}_{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn rejects_path_traversal() {
        let bad = Path::new("/tmp/foo/../etc/passwd");
        assert!(matches!(
            validate_no_traversal(bad),
            Err(GuardError::PathTraversal(_))
        ));
    }

    #[test]
    fn rejects_forbidden_roots() {
        for forbidden in ["/", "/etc", "/usr", "/var", "/var/log", "/home"] {
            assert!(
                matches!(
                    validate_target_root(Path::new(forbidden), None),
                    Err(GuardError::ForbiddenRoot(_))
                ),
                "Expected ForbiddenRoot for {forbidden}"
            );
        }
    }

    #[test]
    fn does_not_follow_symlinks_outside_root() {
        let base = make_temp_dir("symlink_guard");
        let victim_dir = base.join("victim");
        let target_dir = base.join("cache");
        fs::create_dir_all(&victim_dir).unwrap();
        fs::create_dir_all(&target_dir).unwrap();

        let victim_file = victim_dir.join("precious.txt");
        fs::write(&victim_file, b"DO NOT DELETE").unwrap();

        let cache_file = target_dir.join("temp.bin");
        fs::write(&cache_file, b"1234567890").unwrap();

        let evil_link = target_dir.join("escape");
        symlink(&victim_dir, &evil_link).unwrap();

        let opts = GuardOptions {
            dry_run: false,
            preserve_root: true,
            must_be_inside: Some(base.clone()),
            ..Default::default()
        };

        let stats = process_directory(&target_dir, &opts).unwrap();
        assert_eq!(stats.files, 1);
        assert_eq!(stats.bytes, 10);
        assert_eq!(stats.skipped_symlinks, 1);
        assert!(victim_file.exists(), "Victim file must NOT be deleted!");
        assert!(!cache_file.exists(), "Cache file should be deleted");
        assert!(target_dir.exists(), "Root cache dir should be preserved");

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn skips_hardlinked_files() {
        let base = make_temp_dir("hardlink_guard");
        let victim = base.join("important.dat");
        let cache = base.join("cache");
        fs::create_dir_all(&cache).unwrap();
        fs::write(&victim, b"CRITICAL").unwrap();

        let hardlink_in_cache = cache.join("linked.dat");
        fs::hard_link(&victim, &hardlink_in_cache).unwrap();

        let normal_file = cache.join("normal.dat");
        fs::write(&normal_file, b"ok").unwrap();

        let opts = GuardOptions {
            dry_run: false,
            preserve_root: true,
            must_be_inside: Some(base.clone()),
            skip_hardlinks: true,
            ..Default::default()
        };

        let stats = process_directory(&cache, &opts).unwrap();
        assert_eq!(stats.files, 1);
        assert_eq!(stats.skipped_hardlinks, 1);
        assert!(hardlink_in_cache.exists(), "Hardlinked file must be skipped");
        assert!(victim.exists());
        assert!(!normal_file.exists());

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn detects_mount_boundary_mismatch() {
        assert!(is_same_filesystem(42, 42));
        assert!(!is_same_filesystem(42, 99));
    }

    #[test]
    fn detects_toctou_identity_mismatch() {
        let base = make_temp_dir("toctou");
        let f1 = base.join("a.txt");
        let f2 = base.join("b.txt");
        fs::write(&f1, b"first").unwrap();
        fs::write(&f2, b"second").unwrap();
        let meta_f1 = fs::symlink_metadata(&f1).unwrap();
        // Passing f2 path with f1's metadata simulates an inode swap
        let err = verify_file_identity_nofollow(&f2, &meta_f1).unwrap_err();
        assert!(matches!(err, GuardError::ToctouMismatch(_)));
        let _ = fs::remove_dir_all(&base);
    }

    fn is_running_as_root() -> bool {
        let Ok(status) = fs::read_to_string("/proc/self/status") else {
            return false;
        };
        for line in status.lines() {
            if let Some(rest) = line.strip_prefix("Uid:") {
                let mut fields = rest.split_whitespace();
                let _real = fields.next();
                return fields.next() == Some("0");
            }
        }
        false
    }

    #[test]
    fn surfaces_permission_denied_errors_in_stats() {
        if is_running_as_root() {
            eprintln!("skipping permission test when running as root");
            return;
        }

        let base = make_temp_dir("perm_err");
        let cache = base.join("cache");
        let locked = cache.join("locked_subdir");
        fs::create_dir_all(&locked).unwrap();
        fs::set_permissions(&locked, fs::Permissions::from_mode(0o000)).unwrap();

        let opts = GuardOptions {
            dry_run: true,
            must_be_inside: Some(base.clone()),
            ..Default::default()
        };
        let stats = process_directory(&cache, &opts).unwrap();
        // Restore permissions before assertions/cleanup
        let _ = fs::set_permissions(&locked, fs::Permissions::from_mode(0o755));
        let _ = fs::remove_dir_all(&base);

        // When running as non-root, reading 0o000 subdir must record an error (not silently swallowed)
        assert!(!stats.errors.is_empty(), "Permission error must be surfaced in stats.errors");
    }

    #[test]
    fn rejects_symlink_as_target_root() {
        let base = make_temp_dir("symlink_root");
        let real_dir = base.join("real");
        fs::create_dir_all(&real_dir).unwrap();
        let link_root = base.join("link_root");
        symlink(&real_dir, &link_root).unwrap();

        let opts = GuardOptions {
            dry_run: true,
            must_be_inside: Some(base.clone()),
            ..Default::default()
        };
        let err = process_directory(&link_root, &opts).unwrap_err();
        assert!(matches!(err, GuardError::SymlinkTarget(_)));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn dry_run_does_not_delete_files() {
        let base = make_temp_dir("dry_run");
        let cache = base.join("cache");
        fs::create_dir_all(&cache).unwrap();
        let file = cache.join("a.cache");
        fs::write(&file, b"hello world").unwrap();

        let opts = GuardOptions {
            dry_run: true,
            must_be_inside: Some(base.clone()),
            ..Default::default()
        };

        let stats = process_directory(&cache, &opts).unwrap();
        assert_eq!(stats.files, 1);
        assert_eq!(stats.bytes, 11);
        assert!(file.exists(), "Dry-run must not delete files");

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn trash_mode_moves_file_and_writes_trashinfo() {
        let fake_home = make_temp_dir("trash_mode");
        let cache = fake_home.join(".cache/demo");
        fs::create_dir_all(&cache).unwrap();
        let file = cache.join("sample.dat");
        fs::write(&file, b"recoverable").unwrap();

        let opts = GuardOptions {
            dry_run: false,
            preserve_root: true,
            must_be_inside: Some(fake_home.clone()),
            delete_mode: DeleteMode::Trash,
            trash_home: Some(fake_home.clone()),
            ..Default::default()
        };

        let stats = process_directory(&cache, &opts).unwrap();
        assert_eq!(stats.files, 1);
        assert_eq!(stats.bytes, 11);
        assert!(!file.exists(), "Original file should be moved");
        let trashed = fake_home.join(".local/share/Trash/files/sample.dat");
        let info = fake_home.join(".local/share/Trash/info/sample.dat.trashinfo");
        assert!(trashed.exists());
        assert!(info.exists());
        let info_text = fs::read_to_string(&info).unwrap();
        assert!(info_text.contains("DeletionDate=20"));

        assert!(move_file_to_trash(&trashed, &fake_home).is_err());

        let _ = fs::remove_dir_all(&fake_home);
    }

    #[test]
    fn formats_utc_timestamp_accurately() {
        assert_eq!(format_utc_timestamp(0), "1970-01-01T00:00:00");
        assert_eq!(format_utc_timestamp(1_735_689_600), "2025-01-01T00:00:00");
    }

    #[test]
    fn enforces_allowed_extensions_and_exclusions() {
        let base = make_temp_dir("ext_excl");
        let archives = base.join("archives");
        fs::create_dir_all(&archives).unwrap();
        fs::write(archives.join("pkg1.deb"), b"abcd").unwrap();
        fs::write(archives.join("lock"), b"locked").unwrap();
        fs::write(archives.join("readme.txt"), b"keep").unwrap();

        let opts = GuardOptions {
            dry_run: false,
            preserve_root: true,
            allowed_extensions: Some(vec!["deb".to_string()]),
            excluded_names: vec!["lock".to_string()],
            must_be_inside: Some(base.clone()),
            ..Default::default()
        };

        let stats = process_directory(&archives, &opts).unwrap();
        assert_eq!(stats.files, 1);
        assert_eq!(stats.bytes, 4);
        assert!(!archives.join("pkg1.deb").exists());
        assert!(archives.join("lock").exists());
        assert!(archives.join("readme.txt").exists());

        let _ = fs::remove_dir_all(&base);
    }
}

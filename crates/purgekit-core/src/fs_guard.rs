//! Symlink-safe, path-traversal-resistant filesystem scanning and deletion.
//!
//! Security invariants:
//! 1. Never follow symlinks when scanning or deleting (`symlink_metadata` everywhere).
//! 2. Reject any path containing `..` (`Component::ParentDir`).
//! 3. Canonicalize target roots and reject critical OS roots (`/`, `/etc`, `/usr`, etc.).
//! 4. Enforce containment inside an allowed base directory (e.g. `$HOME` for user items).
//! 5. Never remove sockets, FIFOs, or device nodes.

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, SystemTime};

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
];

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FsStats {
    pub bytes: u64,
    pub files: u64,
    pub dirs: u64,
    pub skipped_symlinks: u64,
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
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GuardError {
    PathTraversal(String),
    SymlinkTarget(String),
    ForbiddenRoot(String),
    OutsideAllowedBase { target: String, base: String },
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

/// Safely scans or cleans a target directory according to `options`.
/// If the target does not exist, returns empty `FsStats` without error.
pub fn process_directory(target: &Path, options: &GuardOptions) -> Result<FsStats, GuardError> {
    validate_no_traversal(target)?;
    if !target.exists() {
        // Check if it is a dangling symlink before returning empty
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

    if root_meta.is_file() {
        if matches_extension(&canonical_root, &options.allowed_extensions)
            && is_old_enough(&root_meta, options.min_age)
        {
            stats.bytes += root_meta.len();
            stats.files += 1;
            if !options.dry_run {
                if let Err(e) = fs::remove_file(&canonical_root) {
                    stats
                        .errors
                        .push(format!("{}: {}", canonical_root.display(), e));
                }
            }
        }
        return Ok(stats);
    }

    if !root_meta.is_dir() {
        stats.skipped_protected += 1;
        return Ok(stats);
    }

    walk_dir(&canonical_root, &canonical_root, options, &mut stats);

    if !options.dry_run && !options.preserve_root {
        let _ = fs::remove_dir(&canonical_root);
    }

    Ok(stats)
}

fn walk_dir(dir: &Path, canonical_root: &Path, options: &GuardOptions, stats: &mut FsStats) {
    let entries = match fs::read_dir(dir) {
        Ok(rd) => rd,
        Err(e) => {
            if e.kind() != io::ErrorKind::PermissionDenied {
                stats.errors.push(format!("{}: {}", dir.display(), e));
            } else {
                stats.skipped_protected += 1;
            }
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

        // CRITICAL: Never follow symlinks!
        if ft.is_symlink() {
            stats.skipped_symlinks += 1;
            continue;
        }

        if ft.is_dir() {
            // Double-check containment before descending
            if let Ok(canon_child) = fs::canonicalize(&path) {
                if !canon_child.starts_with(canonical_root) {
                    stats.skipped_symlinks += 1;
                    continue;
                }
            } else {
                stats.skipped_protected += 1;
                continue;
            }

            walk_dir(&path, canonical_root, options, stats);
            stats.dirs += 1;

            if !options.dry_run && options.allowed_extensions.is_none() && options.min_age.is_none()
            {
                // Best-effort remove empty subdirectory; non-empty dirs (e.g. excluded children) stay intact.
                let _ = fs::remove_dir(&path);
            }
        } else if ft.is_file() {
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
                match fs::remove_file(&path) {
                    Ok(()) => {
                        stats.bytes += len;
                        stats.files += 1;
                    }
                    Err(e) => {
                        stats.errors.push(format!("{}: {}", path.display(), e));
                    }
                }
            }
        } else {
            // Sockets, FIFOs, device nodes: never touch.
            stats.skipped_protected += 1;
        }
    }
}

/// Expands a simple single-level glob pattern like `/home/user/.cache/mozilla/firefox/*/cache2`.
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
                // Reject traversal in glob patterns
                return Vec::new();
            }
        }
    }

    current.into_iter().filter(|p| p.exists()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::time::{SystemTime, UNIX_EPOCH};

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
        assert!(matches!(
            validate_target_root(Path::new("/"), None),
            Err(GuardError::ForbiddenRoot(_))
        ));
        assert!(matches!(
            validate_target_root(Path::new("/etc"), None),
            Err(GuardError::ForbiddenRoot(_))
        ));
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

        // Plant a symlink inside cache pointing to victim_dir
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

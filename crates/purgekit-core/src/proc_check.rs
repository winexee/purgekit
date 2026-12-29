//! Detects running desktop applications (browsers, etc.) via `/proc` on Linux
//! so PurgeKit can warn the user and avoid corrupting active profiles/caches.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

/// Returns the list of currently running process names (lowercase) matching any
/// of the given `watch_names`.
pub fn detect_running_processes(watch_names: &[&str]) -> Vec<String> {
    if watch_names.is_empty() {
        return Vec::new();
    }
    detect_running_in_proc(Path::new("/proc"), watch_names)
}

fn detect_running_in_proc(proc_root: &Path, watch_names: &[&str]) -> Vec<String> {
    let mut matched = BTreeSet::new();
    let entries = match fs::read_dir(proc_root) {
        Ok(rd) => rd,
        Err(_) => return Vec::new(),
    };

    for entry in entries.flatten() {
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        // Only inspect numeric PID directories
        if !name_str.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }

        let comm_path = entry.path().join("comm");
        if let Ok(comm) = fs::read_to_string(&comm_path) {
            let comm_trimmed = comm.trim().to_ascii_lowercase();
            for &watch in watch_names {
                if comm_trimmed == watch.to_ascii_lowercase() {
                    matched.insert(watch.to_string());
                }
            }
        }
    }

    matched.into_iter().collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn detects_mock_running_browser() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let fake_proc = std::env::temp_dir().join(format!("purgekit_proc_{nanos}"));
        fs::create_dir_all(fake_proc.join("1234")).unwrap();
        fs::create_dir_all(fake_proc.join("5678")).unwrap();
        fs::create_dir_all(fake_proc.join("notapid")).unwrap();

        fs::write(fake_proc.join("1234/comm"), "firefox-esr\n").unwrap();
        fs::write(fake_proc.join("5678/comm"), "bash\n").unwrap();

        let found = detect_running_in_proc(&fake_proc, &["firefox", "firefox-esr", "chrome"]);
        assert_eq!(found, vec!["firefox-esr".to_string()]);

        let _ = fs::remove_dir_all(&fake_proc);
    }
}

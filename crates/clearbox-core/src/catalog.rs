//! Built-in ClearBox cleanup catalog organized into three intuitive categories:
//! - `common`: Browser caches, thumbnails, trash, user app caches
//! - `system`: APT cache, systemd journald logs, system temp files, Flatpak/Snap remnants (admin)
//! - `developer`: Cargo, pip, npm, uv/yarn caches

use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Category {
    Common,
    System,
    Developer,
}

impl Category {
    pub fn as_str(&self) -> &'static str {
        match self {
            Category::Common => "common",
            Category::System => "system",
            Category::Developer => "developer",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RiskLevel {
    Safe,
    Caution,
}

impl RiskLevel {
    pub fn as_str(&self) -> &'static str {
        match self {
            RiskLevel::Safe => "safe",
            RiskLevel::Caution => "caution",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CleanupAction {
    /// Clean contents of resolved user-relative paths (must remain strictly inside `$HOME`).
    UserPaths {
        rel_globs: &'static [&'static str],
        excluded_names: &'static [&'static str],
    },
    /// Clean contents of fixed, allowlisted system paths (admin-only).
    SystemPaths {
        abs_paths: &'static [&'static str],
        allowed_extensions: Option<&'static [&'static str]>,
        excluded_names: &'static [&'static str],
        min_age_secs: Option<u64>,
    },
    /// Vacuum systemd journal logs via `journalctl --vacuum-time=7d` (admin-only).
    JournaldVacuum {
        scan_path: &'static str,
        vacuum_time: &'static str,
    },
}

#[derive(Debug, Clone)]
pub struct CleanerItem {
    pub id: &'static str,
    pub category: Category,
    pub risk: RiskLevel,
    pub requires_admin: bool,
    pub default_selected: bool,
    pub watch_processes: &'static [&'static str],
    pub action: CleanupAction,
}

/// Returns the complete, immutable built-in catalog of cleanup items.
pub fn catalog_items() -> Vec<CleanerItem> {
    vec![
        // ==================== COMMON CLEANUP ====================
        CleanerItem {
            id: "browser_firefox_cache",
            category: Category::Common,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: true,
            watch_processes: &["firefox", "firefox-esr", "firefox-bin", "librewolf"],
            action: CleanupAction::UserPaths {
                rel_globs: &[
                    ".cache/mozilla/firefox/*/cache2",
                    ".var/app/org.mozilla.firefox/cache/mozilla/firefox/*/cache2",
                ],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "browser_chromium_cache",
            category: Category::Common,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: true,
            watch_processes: &[
                "chrome",
                "chromium",
                "chromium-browser",
                "brave",
                "brave-browser",
                "vivaldi-bin",
                "msedge",
            ],
            action: CleanupAction::UserPaths {
                rel_globs: &[
                    ".cache/google-chrome/*/Cache",
                    ".cache/google-chrome/*/Code Cache",
                    ".cache/chromium/*/Cache",
                    ".cache/chromium/*/Code Cache",
                    ".cache/BraveSoftware/Brave-Browser/*/Cache",
                    ".cache/BraveSoftware/Brave-Browser/*/Code Cache",
                ],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "thumbnails",
            category: Category::Common,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: true,
            watch_processes: &[],
            action: CleanupAction::UserPaths {
                rel_globs: &[".cache/thumbnails"],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "user_trash",
            category: Category::Common,
            risk: RiskLevel::Caution,
            requires_admin: false,
            default_selected: false,
            watch_processes: &[],
            action: CleanupAction::UserPaths {
                rel_globs: &[".local/share/Trash/files", ".local/share/Trash/info"],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "user_shader_font_cache",
            category: Category::Common,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: true,
            watch_processes: &[],
            action: CleanupAction::UserPaths {
                rel_globs: &[".cache/mesa_shader_cache", ".cache/fontconfig"],
                excluded_names: &[],
            },
        },
        // ==================== SYSTEM & PACKAGES (ADMIN) ====================
        CleanerItem {
            id: "apt_cache",
            category: Category::System,
            risk: RiskLevel::Safe,
            requires_admin: true,
            default_selected: false,
            watch_processes: &["apt", "apt-get", "dpkg", "aptitude", "synaptic"],
            action: CleanupAction::SystemPaths {
                abs_paths: &["/var/cache/apt/archives", "/var/cache/apt/archives/partial"],
                allowed_extensions: Some(&["deb"]),
                excluded_names: &["lock", "partial"],
                min_age_secs: None,
            },
        },
        CleanerItem {
            id: "journald_logs",
            category: Category::System,
            risk: RiskLevel::Safe,
            requires_admin: true,
            default_selected: false,
            watch_processes: &[],
            action: CleanupAction::JournaldVacuum {
                scan_path: "/var/log/journal",
                vacuum_time: "7d",
            },
        },
        CleanerItem {
            id: "system_tmp",
            category: Category::System,
            risk: RiskLevel::Caution,
            requires_admin: true,
            default_selected: false,
            watch_processes: &[],
            action: CleanupAction::SystemPaths {
                abs_paths: &["/tmp", "/var/tmp"],
                allowed_extensions: None,
                excluded_names: &[
                    "systemd-private-*",
                    ".X11-unix",
                    ".ICE-unix",
                    ".XIM-unix",
                    ".font-unix",
                    ".Test-unix",
                    "snap-private-tmp",
                    "ssh-*",
                    "tmux-*",
                ],
                // Only clean temporary files older than 24 hours
                min_age_secs: Some(Duration::from_secs(24 * 3600).as_secs()),
            },
        },
        CleanerItem {
            id: "pkg_remnants",
            category: Category::System,
            risk: RiskLevel::Caution,
            requires_admin: true,
            default_selected: false,
            watch_processes: &["snapd", "packagekitd", "flatpak"],
            action: CleanupAction::SystemPaths {
                abs_paths: &["/var/lib/snapd/cache", "/var/cache/PackageKit"],
                allowed_extensions: None,
                excluded_names: &["lock"],
                min_age_secs: None,
            },
        },
        // ==================== DEVELOPER CACHES ====================
        CleanerItem {
            id: "dev_cargo_cache",
            category: Category::Developer,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: false,
            watch_processes: &["cargo", "rustc"],
            action: CleanupAction::UserPaths {
                rel_globs: &[
                    ".cargo/registry/cache",
                    ".cargo/registry/src",
                    ".cargo/git/checkouts",
                ],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "dev_pip_cache",
            category: Category::Developer,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: false,
            watch_processes: &["pip", "pip3"],
            action: CleanupAction::UserPaths {
                rel_globs: &[".cache/pip"],
                excluded_names: &[],
            },
        },
        CleanerItem {
            id: "dev_npm_cache",
            category: Category::Developer,
            risk: RiskLevel::Safe,
            requires_admin: false,
            default_selected: false,
            watch_processes: &["npm", "node"],
            action: CleanupAction::UserPaths {
                rel_globs: &[".npm/_cacache", ".cache/yarn"],
                excluded_names: &[],
            },
        },
    ]
}

/// Finds a catalog item by its exact ID.
pub fn find_item(id: &str) -> Option<CleanerItem> {
    catalog_items().into_iter().find(|item| item.id == id)
}

/// Resolves user-relative glob patterns against `home_dir`.
pub fn resolve_user_paths(home_dir: &Path, rel_globs: &[&str]) -> Vec<PathBuf> {
    let mut out = Vec::new();
    for rel in rel_globs {
        let joined = home_dir.join(rel);
        if rel.contains('*') {
            out.extend(crate::fs_guard::expand_safe_glob(&joined));
        } else if joined.exists() {
            out.push(joined);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn catalog_ids_are_unique_and_valid() {
        let items = catalog_items();
        let mut seen = HashSet::new();
        for item in &items {
            assert!(
                crate::is_valid_item_id(item.id),
                "Invalid item id: {}",
                item.id
            );
            assert!(seen.insert(item.id), "Duplicate item id: {}", item.id);
        }
        assert!(items.iter().any(|i| i.requires_admin));
        assert!(items.iter().any(|i| !i.requires_admin));
    }

    #[test]
    fn admin_items_never_use_user_paths() {
        for item in catalog_items() {
            if item.requires_admin {
                assert!(
                    !matches!(item.action, CleanupAction::UserPaths { .. }),
                    "Admin item {} must not operate on UserPaths",
                    item.id
                );
            }
        }
    }
}

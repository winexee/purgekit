# Changelog

All notable changes to **PurgeKit** are documented in this file.

## [1.0.3] - 2026-12-29
### Added
- **FreeDesktop Trash Manager** (`trash_manager.rs` + sidebar Trash tab): list trashed items with original path and deletion date, single/multi restore with safe collision resolution, corrupted `.trashinfo` handling, permanent delete, and confirmed Empty Trash.
- **Cancellable Large Files Analyzer**: real-time progress reporting, Cancel button, hardlink deduplication via `(dev, ino)`, inaccessible file count, kind filter, size/date sorting, filename search, and multi-select Move to Trash.
- **Local S.M.A.R.T. History & Maintenance Center** (`state_store.py`): per-disk local S.M.A.R.T. delta comparison vs. previous reading, Overview Maintenance Center summary, and local JSON history export (zero telemetry).
- **Security Hardening**: `O_NOFOLLOW` + `(st_dev, st_ino)` TOCTOU checks, hardlink and mount-boundary guards, transparent permission error reporting, strict distro-matched updater with redirect & download size limits, `SECURITY.md`, Python `unittest` suite, and SHA-pinned GitHub Actions CI.

## [1.0.2] - 2026-12-29
### Fixed
- Replaced `Adw.Leaflet` with a fixed horizontal split (`Gtk.Box` + `Gtk.Separator`) so the sidebar and content pane are always visible side by side.
- Replaced Cairo `Gtk.DrawingArea` usage bar with pure GTK 4 CSS segments (removes `python3-gi-cairo` runtime requirement).

## [1.0.1] - 2026-12-29
### Added
- Left-sidebar layout, colored Home Directory Usage bar, Disk Health (S.M.A.R.T.) tab, and About page with manual GitHub Releases update checker and SHA-256 verified `.deb` updater.
- Multi-distro `.deb` matrix CI/CD targeting Ubuntu 24.04+, Debian 12, Debian 13, and Pardus 23 with unified `SHA256SUMS.txt` and automated GitHub Releases.

### Fixed
- Replaced static `.trashinfo` timestamp with real UTC ISO-8601 timestamp and prevented re-trashing files already inside Trash.
- Improved GTK 4.8.3 / Libadwaita 1.2.2 compatibility (`CssProvider` & `ViewStack`).

## [1.0.0] - 2026-12-29
### Added
- Flatpak unused runtimes & app caches, Snap disabled revisions, Pacman cache, Yarn/pnpm caches, opt-in browser sessions/cookies (`Caution`), and broken `.desktop` / empty cache cleanup.
- Large Files & Largest Folders disk analyzer, reversible Move-to-Trash default mode, Cleanup Summary dialog, SVG app icon, and quick selection shortcuts.

## [0.1.0] - 2026-12-29
### Added
- Initial PurgeKit MVP: zero-dependency Rust core (`purgekit-core`, `purgekit-cli`, fail-closed `purgekit-helper`), Polkit policy, single `.desktop` entry, and GTK 4 / Libadwaita GUI with TR/EN and light/dark themes.

# Security Policy & Architecture — PurgeKit

## Privilege Separation (Single Normal-User App)
- The GTK 4 / Libadwaita GUI (`purgekit`) **always runs as an unprivileged user** and explicitly refuses to start if `euid == 0`.
- Privileged actions (system-wide cleanup and read-only S.M.A.R.T. inspection) are isolated in a minimal, zero-dependency Rust binary (`/usr/libexec/purgekit-helper`) invoked on demand via `pkexec` under Polkit (`tr.purgekit.PurgeKit.clean-system`).
- `purgekit-helper` is **fail-closed**:
  - Verifies `euid == 0` via `/proc/self/status` (zero `unsafe` code).
  - Never accepts arbitrary file paths from callers; only fixed allowlisted system item IDs (`apt_cache`, `pacman_cache`, `journald_logs`, `flatpak_unused`, `snap_disabled_revisions`, `system_tmp`, `pkg_remnants`) or strict physical block device paths (`^/dev/(sd[a-z]+|nvme[0-9]+n[0-9]+)$` verified as `S_IFBLK`).
  - Clears environment variables (`env_clear()`) and sets a fixed `PATH=/usr/sbin:/usr/bin:/sbin:/bin` before invoking system utilities.

## Filesystem Defenses (`purgekit-core::fs_guard`)
- **Symlink & TOCTOU protection:** Uses `symlink_metadata` (`lstat`) everywhere, never traverses symlinks, and opens files with `O_NOFOLLOW` to compare `(st_dev, st_ino)` against `fstat(fd)` immediately before removal or trashing.
- **Mount & hardlink boundaries:** Enforces single-filesystem traversal (`st_dev == root_dev`) so bind mounts or sub-mounts are never crossed, and skips hardlinked files (`st_nlink > 1`) to mitigate hardlink attacks in shared directories like `/tmp` and `/var/tmp`.
- **Path containment:** Rejects `..` components, critical system roots (`/`, `/etc`, `/usr`, `/var`, `/home`, etc.), and enforces strict `$HOME` containment for user-level operations.
- **Transparent error reporting:** Permission/access errors are surfaced in results rather than silently ignored.

## Updater Trust Model (`gui/purgekit_app/updater.py`)
- Update checks are **strictly manual** (never automatic background network calls) and never affect offline usage of other tabs.
- Enforces **exact distribution matching** from `/etc/os-release` (`ubuntu`, `pardus`, `debian12`, `debian13`) with no generic `.deb` fallback.
- Enforces HTTPS-only trusted GitHub domains across all HTTP redirects and strict download size upper bounds (50 MiB `.deb`, 256 KiB `SHA256SUMS.txt`).
- **SHA-256 verification** against `SHA256SUMS.txt` is mandatory and fail-closed. Note that SHA-256 verifies download integrity over HTTPS, not independent cryptographic publisher identity; a detached signature verification hook (`verify_detached_signature`) is prepared for future `minisign` / GPG release signing.

## Reporting a Vulnerability
Please report security issues privately or via GitHub Security Advisories at:
https://github.com/winexee/purgekit/security

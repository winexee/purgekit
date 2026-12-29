"""Safe manual GitHub Release checker and hardened SHA-256 verified .deb updater.

Security notes:
- Strict distro matching: only installs a .deb matching /etc/os-release exactly
  (ubuntu, pardus, debian12, debian13). Never falls back to an unrelated .deb.
- Enforces HTTPS-only trusted GitHub download domains across all HTTP redirects.
- Enforces strict download size upper bounds (50 MB for .deb, 256 KB for SHA256SUMS.txt).
- Mandatory fail-closed SHA-256 verification against SHA256SUMS.txt.
  Honest trust boundary: SHA-256 verifies download integrity against the release
  checksum file over HTTPS, not independent cryptographic publisher identity.
  A clean hook (`verify_detached_signature`) is provided for future minisign/GPG support.
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Dict, List, Optional, Tuple

GITHUB_REPO_URL = "https://github.com/winexee/purgekit"
GITHUB_RELEASES_URL = f"{GITHUB_REPO_URL}/releases"
GITHUB_LATEST_API = "https://api.github.com/repos/winexee/purgekit/releases/latest"

ALLOWED_DOWNLOAD_PREFIXES = (
    "https://github.com/winexee/purgekit/",
    "https://objects.githubusercontent.com/",
    "https://release-assets.githubusercontent.com/",
)

SUPPORTED_DISTRO_TAGS = ("ubuntu", "pardus", "debian12", "debian13")
MAX_DEB_BYTES = 50 * 1024 * 1024  # 50 MiB upper bound
MAX_SUMS_BYTES = 256 * 1024  # 256 KiB upper bound

LOCAL_RELEASE_NOTES_TR = """PurgeKit v1.0.3
• Çöp Kutusu Yöneticisi: FreeDesktop Trash listeleme, çakışma korumalı geri yükleme, bozuk .trashinfo yönetimi ve onaylı boşaltma.
• İptal edilebilir Büyük Dosya Analizörü: Gerçek zamanlı ilerleme, hardlink çift sayım koruması, tür filtresi, arama ve çoklu Çöp Kutusu.
• Disk Sağlığı (S.M.A.R.T.) yerel ölçüm geçmişi ve Bakım Merkezi (JSON dışa aktarma, telemetri yok).
• Güvenlik sertleştirmesi: O_NOFOLLOW/TOCTOU, hardlink ve mount sınırı korumaları; sıkı dağıtım eşleşmeli güncelleyici."""

LOCAL_RELEASE_NOTES_EN = """PurgeKit v1.0.3
• FreeDesktop Trash Manager: list trashed items, collision-safe restore, corrupted .trashinfo handling, and confirmed Empty Trash.
• Cancellable Large Files Analyzer: real-time progress, hardlink deduplication, kind filter, search, date/size sort, and multi-select Trash.
• Local S.M.A.R.T. health history with previous-reading deltas and Maintenance Center with local JSON export (zero telemetry).
• Security hardening: O_NOFOLLOW/TOCTOU, hardlink and mount boundary guards; strict distro-matched updater."""


@dataclass
class ReleaseAsset:
    name: str
    download_url: str


@dataclass
class UpdateCheckResult:
    current_version: str
    latest_version: str
    update_available: bool
    html_url: str = GITHUB_RELEASES_URL
    body: str = ""
    assets: Dict[str, ReleaseAsset] = field(default_factory=dict)


def parse_semver(version_str: str) -> Tuple[int, int, int]:
    cleaned = version_str.strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", cleaned)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def detect_distro_tag(os_release_text: Optional[str] = None) -> Optional[str]:
    """Detects exact supported .deb distro tag from /etc/os-release.

    Returns one of ('ubuntu', 'pardus', 'debian12', 'debian13'), or None if unsupported.
    """
    if os_release_text is None:
        os_rel = Path("/etc/os-release")
        if not os_rel.is_file():
            return None
        os_release_text = os_rel.read_text(encoding="utf-8", errors="ignore")

    kv: Dict[str, str] = {}
    for line in os_release_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        kv[k.strip()] = v.strip().strip('"').strip("'").lower()

    distro_id = kv.get("ID", "")
    version_id = kv.get("VERSION_ID", "")
    codename = kv.get("VERSION_CODENAME", "")

    if distro_id == "pardus":
        return "pardus"
    if distro_id == "ubuntu":
        return "ubuntu"
    if distro_id == "debian":
        if version_id.startswith("13") or codename == "trixie":
            return "debian13"
        if version_id.startswith("12") or codename == "bookworm":
            return "debian12"
        return None
    return None


def is_trusted_download_url(url: str) -> bool:
    """Allows ONLY HTTPS URLs on trusted GitHub release asset domains."""
    return isinstance(url, str) and url.startswith(ALLOWED_DOWNLOAD_PREFIXES)


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every HTTP redirect destination against trusted HTTPS GitHub domains."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if not is_trusted_download_url(newurl):
            raise ValueError(f"Fail-closed: rejected untrusted redirect target: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_latest_release(current_version: str, timeout: int = 8) -> UpdateCheckResult:
    """Checks GitHub Releases API for the latest PurgeKit release (manual trigger only)."""
    req = urllib.request.Request(
        GITHUB_LATEST_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PurgeKit/{current_version}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_SUMS_BYTES + 1)
        if len(raw) > MAX_SUMS_BYTES:
            raise ValueError("GitHub API response exceeded safety limit")
        payload = json.loads(raw.decode("utf-8"))

    tag_name = str(payload.get("tag_name", "")).strip()
    latest_ver = tag_name.lstrip("vV") or current_version
    body = str(payload.get("body", "") or "").strip()
    html_url = str(payload.get("html_url", GITHUB_RELEASES_URL) or GITHUB_RELEASES_URL)

    assets: Dict[str, ReleaseAsset] = {}
    for asset in payload.get("assets", []):
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if name and url:
            assets[name] = ReleaseAsset(name=name, download_url=url)

    is_newer = parse_semver(latest_ver) > parse_semver(current_version)
    return UpdateCheckResult(
        current_version=current_version,
        latest_version=latest_ver,
        update_available=is_newer,
        html_url=html_url,
        body=body,
        assets=assets,
    )


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: Path, checksums_text: str) -> bool:
    """Fail-closed SHA-256 verification against a SHA256SUMS.txt file."""
    target_name = file_path.name
    expected_hash: Optional[str] = None
    for line in checksums_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2:
            digest = parts[0].lower()
            fname = parts[-1].lstrip("*")
            if fname == target_name and re.fullmatch(r"[0-9a-f]{64}", digest):
                expected_hash = digest
                break

    if not expected_hash:
        return False

    return compute_sha256(file_path) == expected_hash


def verify_detached_signature(
    file_path: Path, sig_path: Optional[Path] = None
) -> Tuple[bool, str]:
    """Extensibility hook for future publisher signature verification (minisign / GPG).

    Currently returns (True, 'not_configured') when no detached signature is present,
    so callers can enforce cryptographic publisher identity once release signing keys
    are published.
    """
    _ = file_path
    if sig_path is None:
        return (True, "not_configured")
    return (False, "Detached signature verification backend not yet enabled")


def _stream_to_file_limited(stream: BinaryIO, dest: Path, max_bytes: int) -> int:
    """Copies bytes from stream to dest, aborting immediately if max_bytes is exceeded."""
    written = 0
    with dest.open("wb") as out:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                raise ValueError(
                    f"Download exceeded maximum allowed size ({max_bytes} bytes)"
                )
            out.write(chunk)
    return written


def _safe_download(
    url: str, dest: Path, user_agent: str, max_bytes: int, timeout: int = 30
) -> int:
    if not is_trusted_download_url(url):
        raise ValueError(f"Fail-closed: rejected untrusted download URL: {url}")

    opener = urllib.request.build_opener(_TrustedRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        if not is_trusted_download_url(final_url):
            raise ValueError(
                f"Fail-closed: final redirect URL is not trusted: {final_url}"
            )
        cl = resp.headers.get("Content-Length")
        if cl is not None:
            try:
                if int(cl) > max_bytes:
                    raise ValueError(
                        f"Content-Length ({cl}) exceeds maximum allowed size ({max_bytes})"
                    )
            except ValueError as exc:
                if "exceeds maximum" in str(exc):
                    raise
        return _stream_to_file_limited(resp, dest, max_bytes)


def select_distro_asset(
    release: UpdateCheckResult, distro_tag: Optional[str]
) -> ReleaseAsset:
    """Strictly selects ONLY the exact distro-matched .deb asset (no generic fallback)."""
    if not distro_tag or distro_tag not in SUPPORTED_DISTRO_TAGS:
        raise RuntimeError(
            "Fail-closed: unsupported distribution for automatic .deb update. "
            "Please download manually from GitHub Releases."
        )

    suffix = f"-{distro_tag}_amd64.deb"
    for name, asset in release.assets.items():
        if name.endswith(suffix):
            return asset

    raise RuntimeError(
        f"Fail-closed: no matching '{suffix}' package found in release v{release.latest_version}"
    )


def download_and_verify_deb(
    release: UpdateCheckResult, distro_tag: Optional[str] = None
) -> Tuple[Path, str, str]:
    """Downloads exact distro .deb + SHA256SUMS.txt into a secure temp dir and verifies SHA-256.

    Returns (deb_path, distro_tag, sha256_hex).
    """
    tag = distro_tag if distro_tag is not None else detect_distro_tag()
    deb_asset = select_distro_asset(release, tag)
    assert tag is not None

    sums_asset = release.assets.get("SHA256SUMS.txt")
    if sums_asset is None:
        raise RuntimeError("Fail-closed: SHA256SUMS.txt missing from release assets")

    tmp_dir = Path(tempfile.mkdtemp(prefix="purgekit-update-"))
    os.chmod(tmp_dir, 0o700)
    deb_path = tmp_dir / deb_asset.name
    sums_path = tmp_dir / "SHA256SUMS.txt"
    ua = f"PurgeKit/{release.current_version}"

    try:
        _safe_download(deb_asset.download_url, deb_path, ua, MAX_DEB_BYTES, timeout=60)
        _safe_download(sums_asset.download_url, sums_path, ua, MAX_SUMS_BYTES, timeout=15)
        sums_text = sums_path.read_text(encoding="utf-8", errors="ignore")
        if not verify_sha256(deb_path, sums_text):
            raise ValueError(
                f"Fail-closed: SHA-256 checksum mismatch for {deb_asset.name}"
            )
        sig_ok, sig_msg = verify_detached_signature(deb_path, None)
        if not sig_ok:
            raise ValueError(f"Fail-closed: signature check failed: {sig_msg}")
        digest = compute_sha256(deb_path)
        return (deb_path, tag, digest)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def record_update_history(
    version: str,
    distro_tag: str,
    sha256_hex: str,
    status: str,
    history_file: Optional[Path] = None,
) -> None:
    """Appends a local update audit entry to ~/.local/state/purgekit/update_history.json."""
    target = history_file or (
        Path.home() / ".local" / "state" / "purgekit" / "update_history.json"
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        entries: List[dict] = []
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    entries = loaded
            except (json.JSONDecodeError, OSError):
                entries = []

        entries.append(
            {
                "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "version": version,
                "distro": distro_tag,
                "sha256": sha256_hex,
                "status": status,
            }
        )
        # Keep last 25 records
        target.write_text(json.dumps(entries[-25:], indent=2), encoding="utf-8")
    except OSError:
        # Never fail an update just because history logging was unwritable
        pass


def install_verified_deb(
    deb_path: Path,
    version: str = "",
    distro_tag: str = "",
    sha256_hex: str = "",
) -> Tuple[bool, str]:
    """Installs an already SHA-256-verified .deb via pkexec apt-get install -y and cleans up."""
    if not deb_path.is_file() or deb_path.suffix != ".deb":
        return (False, "Invalid .deb package path")

    pkexec = shutil.which("pkexec")
    apt_get = shutil.which("apt-get")
    if not pkexec or not apt_get:
        record_update_history(version, distro_tag, sha256_hex, "manual_required")
        return (False, "pkexec or apt-get not available")

    proc = subprocess.run(
        [pkexec, apt_get, "install", "-y", str(deb_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode in (126, 127):
        record_update_history(version, distro_tag, sha256_hex, "auth_cancelled")
        return (False, "auth_cancelled")
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"apt-get exit {proc.returncode}"
        record_update_history(version, distro_tag, sha256_hex, "install_failed")
        return (False, err)

    # Clean up temporary download directory after successful installation
    shutil.rmtree(deb_path.parent, ignore_errors=True)
    record_update_history(version, distro_tag, sha256_hex, "installed")
    return (True, "ok")

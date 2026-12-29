"""Safe manual GitHub Release checker and SHA-256 verified .deb updater for PurgeKit."""

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple

GITHUB_REPO_URL = "https://github.com/winexee/purgekit"
GITHUB_RELEASES_URL = f"{GITHUB_REPO_URL}/releases"
GITHUB_LATEST_API = "https://api.github.com/repos/winexee/purgekit/releases/latest"

ALLOWED_DOWNLOAD_PREFIXES = (
    "https://github.com/winexee/purgekit/",
    "https://objects.githubusercontent.com/",
    "https://release-assets.githubusercontent.com/",
)

LOCAL_RELEASE_NOTES_TR = """PurgeKit v1.0.1
• Modern Libadwaita sol menülü düzen (Genel Bakış, Temizlik kategorileri, Büyük Dosyalar, Disk Sağlığı, Hakkında).
• Disk Sağlığı sekmesi: lsblk ile disk listesi ve pkexec/purgekit-helper üzerinden salt-okunur S.M.A.R.T. sağlık denetimi.
• Hakkında sayfası: Sürüm notları, manuel güncelleme kontrolü ve SHA-256 doğrulamalı .deb güncelleyici.
• Çoklu dağıtım .deb paketleri (Ubuntu, Pardus 23, Debian 12, Debian 13).
• Flatpak/Snap temizliği, Büyük Dosyalar analizörü ve geri alınabilir Çöp Kutusu modu."""

LOCAL_RELEASE_NOTES_EN = """PurgeKit v1.0.1
• Modern Libadwaita left-sidebar layout (Overview, Cleanup categories, Large Files, Disk Health, About).
• Disk Health tab: physical disk discovery via lsblk and read-only S.M.A.R.T. inspection via pkexec/purgekit-helper.
• About page: release notes, manual update check, and SHA-256 verified .deb updater.
• Multi-distro .deb packages (Ubuntu, Pardus 23, Debian 12, Debian 13).
• Flatpak/Snap cleanup, Large Files analyzer, and reversible Move-to-Trash mode."""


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


def detect_distro_tag(os_release_text: Optional[str] = None) -> str:
    """Detects target .deb distro tag from /etc/os-release (ubuntu, pardus, debian12, debian13)."""
    if os_release_text is None:
        os_rel = Path("/etc/os-release")
        if not os_rel.is_file():
            return "debian12"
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
        return "debian12"
    return "debian12"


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
        payload = json.loads(resp.read().decode("utf-8"))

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

    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower() == expected_hash


def _safe_download(url: str, dest: Path, user_agent: str, timeout: int = 30) -> None:
    if not url.startswith(ALLOWED_DOWNLOAD_PREFIXES):
        raise ValueError(f"Rejected untrusted download URL: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        with dest.open("wb") as out:
            shutil.copyfileobj(resp, out)


def download_and_verify_deb(
    release: UpdateCheckResult, distro_tag: Optional[str] = None
) -> Path:
    """Downloads matching .deb and SHA256SUMS.txt to a temp dir and enforces SHA-256 match."""
    tag = distro_tag or detect_distro_tag()
    deb_asset: Optional[ReleaseAsset] = None

    # Prefer exact distro tag match (e.g. purgekit_1.0.2-ubuntu_amd64.deb)
    for name, asset in release.assets.items():
        if name.endswith(f"-{tag}_amd64.deb"):
            deb_asset = asset
            break

    # Fallback to debian12 if specific distro asset isn't present
    if deb_asset is None:
        for name, asset in release.assets.items():
            if name.endswith("-debian12_amd64.deb") or name.endswith("_amd64.deb"):
                deb_asset = asset
                break

    sums_asset = release.assets.get("SHA256SUMS.txt")
    if deb_asset is None:
        raise RuntimeError(f"No matching .deb asset found for distro '{tag}'")
    if sums_asset is None:
        raise RuntimeError("Fail-closed: SHA256SUMS.txt missing from release assets")

    tmp_dir = Path(tempfile.mkdtemp(prefix="purgekit-update-"))
    deb_path = tmp_dir / deb_asset.name
    sums_path = tmp_dir / "SHA256SUMS.txt"
    ua = f"PurgeKit/{release.current_version}"

    try:
        _safe_download(deb_asset.download_url, deb_path, ua, timeout=60)
        _safe_download(sums_asset.download_url, sums_path, ua, timeout=15)
        sums_text = sums_path.read_text(encoding="utf-8", errors="ignore")
        if not verify_sha256(deb_path, sums_text):
            raise ValueError(
                f"Fail-closed: SHA-256 checksum mismatch for {deb_asset.name}"
            )
        return deb_path
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def install_verified_deb(deb_path: Path) -> Tuple[bool, str]:
    """Installs an already SHA-256-verified .deb via pkexec apt-get install -y."""
    if not deb_path.is_file() or deb_path.suffix != ".deb":
        return (False, "Invalid .deb package path")

    pkexec = shutil.which("pkexec")
    apt_get = shutil.which("apt-get")
    if not pkexec or not apt_get:
        return (False, "pkexec or apt-get not available")

    proc = subprocess.run(
        [pkexec, apt_get, "install", "-y", str(deb_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode in (126, 127):
        return (False, "auth_cancelled")
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"apt-get exit {proc.returncode}"
        return (False, err)
    return (True, "ok")

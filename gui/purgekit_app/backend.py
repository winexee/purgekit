"""Subprocess bridge connecting the GTK 4 GUI to `purgekit-cli` and `pkexec purgekit-helper`."""

import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .models import (
    CleanSummary,
    CleanerItemState,
    DiskHealthResult,
    HomeUsageSummary,
    LargeFileItem,
    LargeFilesReport,
    PhysicalDisk,
    TopDirItem,
    TrashEntry,
    TrashListReport,
)

VALID_SMART_DEV_RE = re.compile(r"^/dev/(sd[a-z]+|nvme[0-9]+n[0-9]+)$")


class PurgeKitBackend:
    """Executes user-space scans/cleans via `purgekit-cli` and privileged ops via `pkexec`."""

    def __init__(self) -> None:
        self.repo_root = Path(__file__).resolve().parents[2]
        self.cli_bin = self._locate_binary("purgekit-cli", ["/usr/bin/purgekit-cli"])
        self.helper_bin = self._locate_binary(
            "purgekit-helper", ["/usr/libexec/purgekit-helper", "/usr/bin/purgekit-helper"]
        )

    def _locate_binary(self, name: str, system_paths: List[str]) -> str:
        env_override = os.environ.get(f"PURGEKIT_{name.upper().replace('-', '_')}_BIN")
        if env_override and Path(env_override).is_file():
            return env_override

        for profile in ("release", "debug"):
            candidate = self.repo_root / "target" / profile / name
            if candidate.is_file():
                return str(candidate)

        for sys_path in system_paths:
            if Path(sys_path).is_file():
                return sys_path

        found = shutil.which(name)
        return found or name

    def list_catalog(self) -> List[CleanerItemState]:
        data = self._run_json([self.cli_bin, "list"])
        items: List[CleanerItemState] = []
        for entry in data.get("items", []):
            default_sel = bool(entry.get("default_selected", False))
            items.append(
                CleanerItemState(
                    id=entry["id"],
                    category=entry["category"],
                    risk=entry["risk"],
                    requires_admin=bool(entry["requires_admin"]),
                    default_selected=default_sel,
                    selected=default_sel,
                )
            )
        return items

    def scan_all(self) -> Dict[str, dict]:
        data = self._run_json([self.cli_bin, "scan"])
        return {entry["id"]: entry for entry in data.get("items", [])}

    def scan_large_files(
        self,
        min_mb: int = 100,
        on_progress: Optional[Callable[[int, int, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[LargeFilesReport]:
        """Runs large-files analysis with real-time progress callback and cancellation support."""
        proc = subprocess.Popen(
            [self.cli_bin, "large-files", "--min-mb", str(min_mb), "--progress"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        stdout_chunks: List[str] = []

        def _read_stdout() -> None:
            assert proc.stdout is not None
            stdout_chunks.append(proc.stdout.read())

        reader = threading.Thread(target=_read_stdout, daemon=True)
        reader.start()

        assert proc.stderr is not None
        for line in proc.stderr:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return None
            line = line.strip()
            if on_progress and line.startswith("{"):
                try:
                    p = json.loads(line)
                    on_progress(
                        int(p.get("scanned_files", 0)),
                        int(p.get("found_files", 0)),
                        int(p.get("inaccessible", 0)),
                    )
                except json.JSONDecodeError:
                    pass

        proc.wait()
        reader.join(timeout=5)
        if cancel_event is not None and cancel_event.is_set():
            return None
        if proc.returncode != 0:
            raise RuntimeError(f"large-files exited with status {proc.returncode}")

        data = json.loads("".join(stdout_chunks))
        files = [
            LargeFileItem(
                path=f["path"],
                name=f["name"],
                size_bytes=int(f["size_bytes"]),
                kind=f.get("kind", "other"),
                modified_epoch=int(f.get("modified_epoch", 0)),
            )
            for f in data.get("files", [])
        ]
        top_dirs = [
            TopDirItem(
                path=d["path"],
                name=d["name"],
                size_bytes=int(d["size_bytes"]),
                file_count=int(d["file_count"]),
            )
            for d in data.get("top_dirs", [])
        ]
        return LargeFilesReport(
            scanned_files=int(data.get("scanned_files", 0)),
            inaccessible_count=int(data.get("inaccessible_count", 0)),
            skipped_symlinks=int(data.get("skipped_symlinks", 0)),
            deduplicated_hardlinks=int(data.get("deduplicated_hardlinks", 0)),
            files=files,
            top_dirs=top_dirs,
        )

    def list_trash(self) -> TrashListReport:
        data = self._run_json([self.cli_bin, "trash-list"])
        items = [
            TrashEntry(
                name=i["name"],
                original_path=i.get("original_path", ""),
                deletion_date=i.get("deletion_date", ""),
                size_bytes=int(i.get("size_bytes", 0)),
                is_dir=bool(i.get("is_dir", False)),
                has_valid_info=bool(i.get("has_valid_info", False)),
            )
            for i in data.get("items", [])
        ]
        return TrashListReport(
            total_bytes=int(data.get("total_bytes", 0)),
            total_items=int(data.get("total_items", 0)),
            items=items,
            errors=list(data.get("errors", [])),
        )

    def restore_trash(self, names: List[str]) -> dict:
        if not names:
            return {"processed": 0, "freed_bytes": 0, "restored_paths": [], "errors": []}
        return self._run_json([self.cli_bin, "trash-restore", "--names", *names])

    def delete_trash(self, names: List[str]) -> dict:
        if not names:
            return {"processed": 0, "freed_bytes": 0, "restored_paths": [], "errors": []}
        return self._run_json([self.cli_bin, "trash-delete", "--names", *names])

    def empty_trash(self) -> dict:
        return self._run_json([self.cli_bin, "trash-empty"])

    def compute_home_usage(self) -> HomeUsageSummary:
        """Computes filesystem usage for $HOME plus Videos & Downloads breakdown (no symlinks)."""
        home = Path.home()
        try:
            st = os.statvfs(home)
            total = st.f_blocks * st.f_frsize
            free = st.f_bavail * st.f_frsize
        except OSError:
            return HomeUsageSummary()

        videos = self._dir_size_no_symlinks(home / "Videos") + self._dir_size_no_symlinks(
            home / "Videolar"
        )
        downloads = self._dir_size_no_symlinks(home / "Downloads") + self._dir_size_no_symlinks(
            home / "İndirilenler"
        )
        used = max(0, total - free)
        other_used = max(0, used - videos - downloads)
        return HomeUsageSummary(
            total_bytes=total,
            free_bytes=free,
            videos_bytes=videos,
            downloads_bytes=downloads,
            other_used_bytes=other_used,
        )

    def _dir_size_no_symlinks(self, root: Path) -> int:
        if not root.exists() or root.is_symlink() or not root.is_dir():
            return 0
        total = 0
        stack = [root]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                continue
        return total

    def list_physical_disks(self) -> Tuple[List[PhysicalDisk], bool]:
        """Lists physical disks as normal user via `purgekit-cli list-disks`."""
        data = self._run_json([self.cli_bin, "list-disks"])
        smartctl_installed = bool(data.get("smartctl_installed", False))
        disks: List[PhysicalDisk] = []
        for dev in data.get("lsblk", {}).get("blockdevices", []):
            if dev.get("type") != "disk":
                continue
            name = str(dev.get("name", "")).strip()
            if not name:
                continue
            dev_path = f"/dev/{name}"
            size_raw = dev.get("size", 0)
            try:
                size_bytes = int(size_raw)
            except (TypeError, ValueError):
                size_bytes = 0
            rota = bool(dev.get("rota", False))
            tran = str(dev.get("tran") or "").strip().upper()
            model = str(dev.get("model") or name).strip()
            disks.append(
                PhysicalDisk(
                    name=name,
                    device_path=dev_path,
                    model=model,
                    size_bytes=size_bytes,
                    rotational=rota,
                    transport=tran or ("NVME" if name.startswith("nvme") else "DISK"),
                    supported_for_smart=bool(VALID_SMART_DEV_RE.match(dev_path)),
                )
            )
        return disks, smartctl_installed

    def inspect_disk_health(self, device_path: str) -> DiskHealthResult:
        """Runs read-only S.M.A.R.T. inspection via `pkexec purgekit-helper disk-health <dev>`."""
        if not VALID_SMART_DEV_RE.match(device_path):
            return DiskHealthResult(
                device=device_path,
                ok=False,
                smart_unsupported=True,
                status="unsupported",
                error=f"Unsupported device path: {device_path}",
            )

        pkexec = shutil.which("pkexec")
        if not pkexec:
            return DiskHealthResult(
                device=device_path,
                ok=False,
                error="pkexec not found on system",
            )

        proc = subprocess.run(
            [pkexec, self.helper_bin, "disk-health", device_path],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode in (126, 127):
            return DiskHealthResult(
                device=device_path,
                ok=False,
                auth_cancelled=True,
                error="Authentication cancelled",
            )

        stdout = proc.stdout.strip()
        if not stdout:
            return DiskHealthResult(
                device=device_path,
                ok=False,
                error=proc.stderr.strip() or f"Helper exited with {proc.returncode}",
            )

        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            return DiskHealthResult(device=device_path, ok=False, error=str(exc))

        if payload.get("smartctl_missing"):
            return DiskHealthResult(
                device=device_path,
                ok=False,
                smartctl_missing=True,
                error=str(payload.get("error", "smartctl not installed")),
            )

        if not payload.get("ok"):
            return DiskHealthResult(
                device=device_path,
                ok=False,
                error=str(payload.get("error", "SMART query failed")),
            )

        return parse_smartctl_json(device_path, payload.get("smartctl", {}))

    def trash_file(self, path: str) -> int:
        data = self._run_json([self.cli_bin, "trash-file", "--path", path])
        if not data.get("ok", False):
            raise RuntimeError(str(data.get("error", "Failed to move file to Trash")))
        return int(data.get("freed_bytes", 0))

    def clean_selected(
        self,
        user_ids: List[str],
        admin_ids: List[str],
        delete_mode: str = "trash",
    ) -> CleanSummary:
        summary = CleanSummary(delete_mode=delete_mode)

        if user_ids:
            data = self._run_json(
                [self.cli_bin, "clean", "--ids", ",".join(user_ids), "--mode", delete_mode]
            )
            self._merge_clean_response(summary, data)

        if admin_ids:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                summary.errors.append("pkexec not found on system")
                return summary

            proc = subprocess.run(
                [pkexec, self.helper_bin, "clean", "--ids", ",".join(admin_ids)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode in (126, 127):
                summary.auth_cancelled = True
                return summary

            stdout = proc.stdout.strip()
            if stdout:
                try:
                    data = json.loads(stdout)
                    if data.get("ok") is False and data.get("error"):
                        summary.errors.append(str(data["error"]))
                    else:
                        self._merge_clean_response(summary, data)
                except json.JSONDecodeError as exc:
                    summary.errors.append(f"Invalid helper JSON: {exc}")
            elif proc.returncode != 0:
                summary.errors.append(proc.stderr.strip() or f"Helper exited with {proc.returncode}")

        return summary

    def _merge_clean_response(self, summary: CleanSummary, data: dict) -> None:
        summary.freed_bytes += int(data.get("freed_bytes", 0))
        summary.deleted_files += int(data.get("deleted_files", 0))
        for item in data.get("items", []):
            status = item.get("status")
            if status == "cleaned":
                summary.cleaned_items += 1
            elif status == "skipped_running_app":
                for app in item.get("running_processes", []):
                    if app not in summary.skipped_running:
                        summary.skipped_running.append(app)
            for err in item.get("errors", []):
                summary.errors.append(f"{item.get('id', '?')}: {err}")

    def _run_json(self, cmd: List[str]) -> dict:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                proc.stderr.strip() or proc.stdout.strip() or f"Command failed: {' '.join(cmd)}"
            )
        return json.loads(proc.stdout)


def parse_smartctl_json(device: str, smart: dict) -> DiskHealthResult:
    """Parses `smartctl -j -i -H -A` JSON into a structured DiskHealthResult."""
    res = DiskHealthResult(device=device, ok=True)
    res.model_name = str(smart.get("model_name") or "")

    # Check if SMART is unsupported (e.g. VM / virtual disk / USB bridge)
    smart_support = smart.get("smart_support", {})
    if smart_support and smart_support.get("available") is False:
        res.smart_unsupported = True
        res.status = "unsupported"
        return res

    # Messages indicating unsupported/failed open
    messages = smart.get("smartctl", {}).get("messages", [])
    msg_text = " ".join(str(m.get("string", "")) for m in messages)
    if "Unable to detect device type" in msg_text or "SMART support is: Unavailable" in msg_text:
        res.smart_unsupported = True
        res.status = "unsupported"
        res.error = msg_text
        return res

    # Temperature
    temp = smart.get("temperature", {})
    if isinstance(temp, dict) and temp.get("current") is not None:
        res.temperature_c = int(temp["current"])

    # Power-on hours
    poh = smart.get("power_on_time", {})
    if isinstance(poh, dict) and poh.get("hours") is not None:
        res.power_on_hours = int(poh["hours"])

    # NVMe health log
    nvme = smart.get("nvme_smart_health_information_log", {})
    if isinstance(nvme, dict) and nvme:
        if nvme.get("percentage_used") is not None:
            used = int(nvme["percentage_used"])
            res.nvme_remaining_life_pct = max(0, 100 - used)
        if nvme.get("available_spare") is not None:
            res.nvme_available_spare_pct = int(nvme["available_spare"])
        if res.temperature_c is None and nvme.get("temperature") is not None:
            res.temperature_c = int(nvme["temperature"])
        if res.power_on_hours is None and nvme.get("power_on_hours") is not None:
            res.power_on_hours = int(nvme["power_on_hours"])

    # ATA / SATA SMART attributes (Reallocated Sector Ct = 5, Current Pending Sector = 197)
    ata_table = smart.get("ata_smart_attributes", {}).get("table", [])
    for attr in ata_table:
        attr_id = attr.get("id")
        raw_val = attr.get("raw", {}).get("value")
        if raw_val is None:
            continue
        if attr_id == 5:
            res.sata_reallocated_sectors = int(raw_val)
        elif attr_id == 197:
            res.sata_pending_sectors = int(raw_val)

    # Overall status classification: healthy / caution / critical
    smart_status = smart.get("smart_status", {})
    passed: Optional[bool] = (
        smart_status.get("passed") if isinstance(smart_status, dict) else None
    )

    if passed is False:
        res.status = "critical"
    elif (
        (res.sata_reallocated_sectors and res.sata_reallocated_sectors > 0)
        or (res.sata_pending_sectors and res.sata_pending_sectors > 0)
        or (res.nvme_remaining_life_pct is not None and res.nvme_remaining_life_pct <= 15)
        or (res.temperature_c is not None and res.temperature_c >= 65)
    ):
        res.status = "caution"
    elif passed is True:
        res.status = "healthy"
    else:
        res.smart_unsupported = True
        res.status = "unsupported"

    return res

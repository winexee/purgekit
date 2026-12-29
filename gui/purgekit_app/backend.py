"""Subprocess bridge connecting the GTK 4 GUI to `purgekit-cli` and `pkexec purgekit-helper`."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List

from .models import (
    CleanSummary,
    CleanerItemState,
    LargeFileItem,
    LargeFilesReport,
    TopDirItem,
)


class PurgeKitBackend:
    """Executes user-space scans/cleans via `purgekit-cli` and privileged cleans via `pkexec`."""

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

    def scan_large_files(self, min_mb: int = 100) -> LargeFilesReport:
        data = self._run_json([self.cli_bin, "large-files", "--min-mb", str(min_mb)])
        files = [
            LargeFileItem(
                path=f["path"],
                name=f["name"],
                size_bytes=int(f["size_bytes"]),
                kind=f.get("kind", "other"),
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
            skipped_symlinks=int(data.get("skipped_symlinks", 0)),
            files=files,
            top_dirs=top_dirs,
        )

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

        # 1. Clean normal user items directly as normal user
        if user_ids:
            data = self._run_json(
                [self.cli_bin, "clean", "--ids", ",".join(user_ids), "--mode", delete_mode]
            )
            self._merge_clean_response(summary, data)

        # 2. Clean system/admin items in a SINGLE pkexec invocation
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

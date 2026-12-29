"""Subprocess bridge connecting the GTK 4 GUI to `purgekit-cli` and `pkexec purgekit-helper`."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from .models import CleanSummary, CleanerItemState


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

        # Prefer local cargo build during development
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
            items.append(
                CleanerItemState(
                    id=entry["id"],
                    category=entry["category"],
                    risk=entry["risk"],
                    requires_admin=bool(entry["requires_admin"]),
                    selected=bool(entry.get("default_selected", False)),
                )
            )
        return items

    def scan_all(self) -> Dict[str, dict]:
        data = self._run_json([self.cli_bin, "scan"])
        return {entry["id"]: entry for entry in data.get("items", [])}

    def clean_selected(
        self, user_ids: List[str], admin_ids: List[str]
    ) -> CleanSummary:
        summary = CleanSummary()

        # 1. Clean normal user items directly as normal user
        if user_ids:
            data = self._run_json([self.cli_bin, "clean", "--ids", ",".join(user_ids)])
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
            # pkexec returns 126 when user dismisses the auth dialog, 127 when not authorized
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
            if status == "skipped_running_app":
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

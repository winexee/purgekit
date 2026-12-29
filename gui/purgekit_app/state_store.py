"""100% local JSON history storage for S.M.A.R.T. readings and Maintenance Center (zero telemetry)."""

import datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import DiskHealthResult


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LocalStateStore:
    """Persists local-only SMART and maintenance history under ~/.local/state/purgekit."""

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        self.state_dir = state_dir or (Path.home() / ".local" / "state" / "purgekit")
        self.smart_file = self.state_dir / "smart_history.json"
        self.maint_file = self.state_dir / "maintenance_history.json"

    def _read_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default

    def _write_json(self, path: Path, data: Any) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    # ==================== S.M.A.R.T. History ====================

    def get_smart_history(self, device: str) -> List[Dict[str, Any]]:
        all_data = self._read_json(self.smart_file, {})
        if not isinstance(all_data, dict):
            return []
        entries = all_data.get(device, [])
        return entries if isinstance(entries, list) else []

    def record_smart_snapshot(self, res: DiskHealthResult) -> Optional[Dict[str, Any]]:
        """Records a valid SMART reading and returns the previous snapshot (if any) for comparison."""
        if not res.ok or res.smart_unsupported:
            return None

        all_data = self._read_json(self.smart_file, {})
        if not isinstance(all_data, dict):
            all_data = {}

        history: List[Dict[str, Any]] = all_data.get(res.device, [])
        if not isinstance(history, list):
            history = []

        previous = history[-1] if history else None
        snapshot = {
            "timestamp_utc": _utc_now_iso(),
            "status": res.status,
            "temperature_c": res.temperature_c,
            "power_on_hours": res.power_on_hours,
            "nvme_remaining_life_pct": res.nvme_remaining_life_pct,
            "nvme_available_spare_pct": res.nvme_available_spare_pct,
            "sata_reallocated_sectors": res.sata_reallocated_sectors,
            "sata_pending_sectors": res.sata_pending_sectors,
        }
        history.append(snapshot)
        all_data[res.device] = history[-30:]  # Keep last 30 readings per disk
        self._write_json(self.smart_file, all_data)
        return previous

    # ==================== Maintenance Center History ====================

    def load_maintenance_state(self) -> Dict[str, Any]:
        default = {
            "last_scan_utc": "",
            "last_clean_utc": "",
            "total_freed_bytes": 0,
            "total_cleaned_files": 0,
            "total_failed_ops": 0,
            "last_clean_freed_bytes": 0,
            "last_clean_files": 0,
            "last_clean_errors": 0,
            "recent_runs": [],
        }
        data = self._read_json(self.maint_file, default)
        if not isinstance(data, dict):
            return default
        for k, v in default.items():
            data.setdefault(k, v)
        return data

    def record_scan_event(self, reclaimable_bytes: int, total_files: int) -> Dict[str, Any]:
        state = self.load_maintenance_state()
        state["last_scan_utc"] = _utc_now_iso()
        state["last_scan_reclaimable_bytes"] = int(reclaimable_bytes)
        state["last_scan_files"] = int(total_files)
        self._write_json(self.maint_file, state)
        return state

    def record_clean_event(
        self,
        freed_bytes: int,
        deleted_files: int,
        failed_count: int,
        delete_mode: str,
    ) -> Dict[str, Any]:
        state = self.load_maintenance_state()
        now = _utc_now_iso()
        state["last_clean_utc"] = now
        state["last_clean_freed_bytes"] = int(freed_bytes)
        state["last_clean_files"] = int(deleted_files)
        state["last_clean_errors"] = int(failed_count)
        state["total_freed_bytes"] = int(state.get("total_freed_bytes", 0)) + int(freed_bytes)
        state["total_cleaned_files"] = int(state.get("total_cleaned_files", 0)) + int(
            deleted_files
        )
        state["total_failed_ops"] = int(state.get("total_failed_ops", 0)) + int(failed_count)

        runs = state.get("recent_runs", [])
        if not isinstance(runs, list):
            runs = []
        runs.append(
            {
                "timestamp_utc": now,
                "freed_bytes": int(freed_bytes),
                "deleted_files": int(deleted_files),
                "failed_count": int(failed_count),
                "mode": delete_mode,
            }
        )
        state["recent_runs"] = runs[-30:]
        self._write_json(self.maint_file, state)
        return state

    def export_all_history(self, dest_path: Path) -> Path:
        """Exports local maintenance and SMART history to a standalone JSON file (no telemetry)."""
        payload = {
            "exported_at_utc": _utc_now_iso(),
            "telemetry": "none",
            "maintenance": self.load_maintenance_state(),
            "smart_history": self._read_json(self.smart_file, {}),
        }
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return dest_path

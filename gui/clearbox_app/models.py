"""Data models for ClearBox catalog items, scan results, and clean results."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class CleanerItemState:
    id: str
    category: str
    risk: str  # "safe" | "caution"
    requires_admin: bool
    selected: bool
    bytes: int = 0
    files: int = 0
    skipped_symlinks: int = 0
    running_processes: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    scanned: bool = False


@dataclass
class CleanSummary:
    freed_bytes: int = 0
    deleted_files: int = 0
    skipped_running: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    auth_cancelled: bool = False


def format_bytes(num_bytes: int) -> str:
    """Formats byte counts into human-readable units (B, KB, MB, GB)."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    value = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{num_bytes} B"

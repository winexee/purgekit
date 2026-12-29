"""Data models for PurgeKit catalog items, scan results, clean results, and large files."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class CleanerItemState:
    id: str
    category: str
    risk: str  # "safe" | "caution"
    requires_admin: bool
    default_selected: bool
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
    cleaned_items: int = 0
    skipped_running: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    auth_cancelled: bool = False
    delete_mode: str = "trash"


@dataclass
class LargeFileItem:
    path: str
    name: str
    size_bytes: int
    kind: str


@dataclass
class TopDirItem:
    path: str
    name: str
    size_bytes: int
    file_count: int


@dataclass
class LargeFilesReport:
    scanned_files: int = 0
    skipped_symlinks: int = 0
    files: List[LargeFileItem] = field(default_factory=list)
    top_dirs: List[TopDirItem] = field(default_factory=list)


def format_bytes(num_bytes: int) -> str:
    """Formats byte counts into human-readable units (B, KB, MB, GB, TB)."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    value = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{num_bytes} B"

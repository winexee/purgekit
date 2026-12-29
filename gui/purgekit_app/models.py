"""Data models for PurgeKit catalog, scan/clean results, large files, trash, disk health, and home usage."""

from dataclasses import dataclass, field
from typing import List, Optional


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
    modified_epoch: int = 0
    selected: bool = False


@dataclass
class TopDirItem:
    path: str
    name: str
    size_bytes: int
    file_count: int


@dataclass
class LargeFilesReport:
    scanned_files: int = 0
    inaccessible_count: int = 0
    skipped_symlinks: int = 0
    deduplicated_hardlinks: int = 0
    files: List[LargeFileItem] = field(default_factory=list)
    top_dirs: List[TopDirItem] = field(default_factory=list)


@dataclass
class TrashEntry:
    name: str
    original_path: str
    deletion_date: str
    size_bytes: int
    is_dir: bool
    has_valid_info: bool
    selected: bool = False


@dataclass
class TrashListReport:
    total_bytes: int = 0
    total_items: int = 0
    items: List[TrashEntry] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass
class HomeUsageSummary:
    total_bytes: int = 0
    free_bytes: int = 0
    videos_bytes: int = 0
    downloads_bytes: int = 0
    other_used_bytes: int = 0


@dataclass
class PhysicalDisk:
    name: str
    device_path: str
    model: str
    size_bytes: int
    rotational: bool
    transport: str
    supported_for_smart: bool


@dataclass
class DiskHealthResult:
    device: str
    ok: bool
    smartctl_missing: bool = False
    auth_cancelled: bool = False
    smart_unsupported: bool = False
    status: str = "unknown"  # "healthy" | "caution" | "critical" | "unsupported" | "unknown"
    temperature_c: Optional[int] = None
    power_on_hours: Optional[int] = None
    nvme_remaining_life_pct: Optional[int] = None
    nvme_available_spare_pct: Optional[int] = None
    sata_reallocated_sectors: Optional[int] = None
    sata_pending_sectors: Optional[int] = None
    model_name: str = ""
    error: str = ""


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

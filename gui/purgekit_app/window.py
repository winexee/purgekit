"""Main PurgeKit GTK 4 / Libadwaita window with left sidebar navigation.

Strictly compatible with GTK 4.8.3 / Libadwaita 1.2.2 (Debian 12, Pardus 23, Ubuntu 24.04+).
"""

import datetime
import os
import subprocess
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from . import __version__
from .backend import PurgeKitBackend
from .i18n import Translator
from .models import (
    CleanSummary,
    CleanerItemState,
    DiskHealthResult,
    HomeUsageSummary,
    LargeFileItem,
    LargeFilesReport,
    PhysicalDisk,
    TrashEntry,
    TrashListReport,
    format_bytes,
)
from .state_store import LocalStateStore
from .updater import (
    GITHUB_RELEASES_URL,
    GITHUB_REPO_URL,
    LOCAL_RELEASE_NOTES_EN,
    LOCAL_RELEASE_NOTES_TR,
    UpdateCheckResult,
    check_latest_release,
    download_and_verify_deb,
    install_verified_deb,
)

THRESHOLD_MB_OPTIONS = [50, 100, 250, 500]
KIND_FILTER_KEYS = ["all", "video", "disk_image", "archive", "document", "audio", "image", "other"]

NAV_PAGES: List[Tuple[str, str, str]] = [
    ("overview", "nav_overview", "view-grid-symbolic"),
    ("common", "nav_common", "edit-clear-all-symbolic"),
    ("system", "nav_system", "system-software-install-symbolic"),
    ("developer", "nav_developer", "utilities-terminal-symbolic"),
    ("large_files", "nav_large_files", "drive-harddisk-symbolic"),
    ("trash", "nav_trash", "user-trash-symbolic"),
    ("disk_health", "nav_disk_health", "drive-multidisk-symbolic"),
    ("about", "nav_about", "help-about-symbolic"),
]

APP_CSS = """
.sidebar-footer {
    padding: 8px 14px;
    font-size: 11px;
    font-weight: 600;
    opacity: 0.72;
}

.summary-card {
    padding: 18px 20px;
    border-radius: 14px;
}

.hero-size {
    font-size: 24px;
    font-weight: 800;
}

.section-heading {
    font-size: 16px;
    font-weight: 700;
}

.badge-pill {
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
}

.badge-safe {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}

.badge-caution {
    background-color: alpha(@warning_color, 0.18);
    color: @warning_color;
}

.badge-critical {
    background-color: alpha(@error_color, 0.18);
    color: @error_color;
}

.badge-admin {
    background-color: alpha(@accent_color, 0.16);
    color: @accent_color;
}

.badge-kind {
    background-color: alpha(@window_fg_color, 0.10);
    color: @window_fg_color;
}

.warning-banner {
    padding: 10px 14px;
    border-radius: 10px;
    background-color: alpha(@warning_color, 0.16);
    color: @warning_color;
    font-weight: 600;
}

.info-banner {
    padding: 12px 14px;
    border-radius: 10px;
    background-color: alpha(@accent_color, 0.12);
    color: @accent_color;
    font-weight: 600;
}

.size-label {
    font-weight: 600;
    min-width: 110px;
}

.usage-bar-track {
    min-height: 16px;
    border-radius: 8px;
    background-color: alpha(@window_fg_color, 0.12);
}

.bar-seg-videos { background-color: #3584E4; min-height: 16px; }
.bar-seg-downloads { background-color: #2EC27E; min-height: 16px; }
.bar-seg-other { background-color: #E5A50A; min-height: 16px; }

.legend-dot {
    min-width: 10px;
    min-height: 10px;
    border-radius: 5px;
}

.dot-videos { background-color: #3584E4; }
.dot-downloads { background-color: #2EC27E; }
.dot-other { background-color: #E5A50A; }
.dot-free { background-color: alpha(@window_fg_color, 0.18); }

.notes-box {
    padding: 12px 14px;
    border-radius: 10px;
    background-color: alpha(@window_fg_color, 0.04);
}
"""


class ItemRowWidgets:
    def __init__(
        self,
        row: Adw.ActionRow,
        check: Gtk.CheckButton,
        risk_badge: Gtk.Label,
        admin_badge: Optional[Gtk.Label],
        size_label: Gtk.Label,
    ) -> None:
        self.row = row
        self.check = check
        self.risk_badge = risk_badge
        self.admin_badge = admin_badge
        self.size_label = size_label


class PurgeKitWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, backend: PurgeKitBackend) -> None:
        super().__init__(application=app)
        self.backend = backend
        self.state_store = LocalStateStore()
        self.tr = Translator("tr")
        self.is_dark = False
        self.busy = False
        self.lf_busy = False
        self.disk_inspect_busy = False
        self.update_check_busy = False
        self.update_install_busy = False
        self.has_scanned = False
        self.delete_mode = "trash"
        self.current_page = "overview"

        self.items: Dict[str, CleanerItemState] = {}
        self.row_widgets: Dict[str, ItemRowWidgets] = {}
        self.category_groups: Dict[str, Adw.PreferencesGroup] = {}
        self.overview_cat_rows: Dict[str, Adw.ActionRow] = {}
        self.nav_labels: Dict[str, Gtk.Label] = {}
        self.nav_rows: Dict[str, Gtk.ListBoxRow] = {}

        self.home_usage = HomeUsageSummary()
        self.lf_report: Optional[LargeFilesReport] = None
        self.lf_cancel_event: Optional[threading.Event] = None
        self.lf_dir_rows: List[Gtk.Widget] = []
        self.lf_file_rows: List[Gtk.Widget] = []

        self.trash_report: TrashListReport = TrashListReport()
        self.trash_rows: List[Gtk.Widget] = []

        self.disks: List[PhysicalDisk] = []
        self.smartctl_installed = True
        self.disk_health_cache: Dict[str, DiskHealthResult] = {}
        self.disk_prev_snapshot: Dict[str, Optional[dict]] = {}
        self.disk_rows: List[Gtk.Widget] = []

        self.latest_release: Optional[UpdateCheckResult] = None
        self.downloaded_deb_dir: Optional[str] = None

        self.set_default_size(1060, 680)
        self.set_size_request(860, 560)

        self._install_css()
        self._build_ui()
        self._load_catalog()
        self._apply_translations()
        self._load_initial_async_data()

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        if hasattr(provider, "load_from_string"):
            provider.load_from_string(APP_CSS)
        else:
            provider.load_from_data(APP_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _find_logo_svg(self) -> Optional[str]:
        candidates = [
            self.backend.repo_root / "data" / "tr.purgekit.PurgeKit.svg",
            Path("/usr/share/icons/hicolor/scalable/apps/tr.purgekit.PurgeKit.svg"),
        ]
        for p in candidates:
            if p.is_file():
                return str(p)
        return None

    # ==================== Main Layout (Fixed Horizontal Split) ====================

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        # Single full-width HeaderBar on top + never-folding horizontal split below
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.toast_overlay.set_child(root_box)

        header = Adw.HeaderBar()

        brand_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        svg_path = self._find_logo_svg()
        if svg_path:
            brand_icon = Gtk.Image.new_from_file(svg_path)
            brand_icon.set_pixel_size(20)
        else:
            brand_icon = Gtk.Image.new_from_icon_name("tr.purgekit.PurgeKit")
        brand_box.append(brand_icon)
        brand_lbl = Gtk.Label(label="PurgeKit")
        brand_lbl.add_css_class("heading")
        brand_box.append(brand_lbl)
        header.pack_start(brand_box)

        self.page_title_widget = Adw.WindowTitle(title="PurgeKit", subtitle="")
        header.set_title_widget(self.page_title_widget)

        self.lang_button = Gtk.Button(label="TR")
        self.lang_button.connect("clicked", self._on_toggle_language)
        header.pack_end(self.lang_button)

        self.theme_button = Gtk.Button(icon_name="weather-clear-night-symbolic")
        self.theme_button.connect("clicked", self._on_toggle_theme)
        header.pack_end(self.theme_button)

        root_box.append(header)

        # Fixed horizontal split: Sidebar (230px) | Separator | Content Stack (hexpand)
        self.main_split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.main_split.set_hexpand(True)
        self.main_split.set_vexpand(True)
        root_box.append(self.main_split)

        # --- Left Sidebar (fixed width, never expands to steal content width) ---
        self.sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.sidebar_box.set_size_request(230, -1)
        self.sidebar_box.set_hexpand(False)
        self.sidebar_box.set_vexpand(True)
        self.sidebar_box.add_css_class("sidebar-pane")

        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_vexpand(True)
        sidebar_scroll.set_hexpand(False)
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sidebar_box.append(sidebar_scroll)

        self.nav_listbox = Gtk.ListBox()
        self.nav_listbox.add_css_class("navigation-sidebar")
        self.nav_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.nav_listbox.connect("row-selected", self._on_nav_row_selected)
        sidebar_scroll.set_child(self.nav_listbox)

        for page_id, label_key, icon_name in NAV_PAGES:
            row = Gtk.ListBoxRow()
            row.page_id = page_id  # type: ignore[attr-defined]
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hbox.set_margin_top(6)
            hbox.set_margin_bottom(6)
            hbox.set_margin_start(6)
            hbox.set_margin_end(6)
            hbox.append(Gtk.Image.new_from_icon_name(icon_name))
            lbl = Gtk.Label(label=label_key)
            lbl.set_xalign(0.0)
            hbox.append(lbl)
            row.set_child(hbox)
            self.nav_listbox.append(row)
            self.nav_labels[page_id] = lbl
            self.nav_rows[page_id] = row

        # Bottom sidebar status footer: v1.0.3 • Güvenli
        self.sidebar_footer_label = Gtk.Label()
        self.sidebar_footer_label.set_xalign(0.0)
        self.sidebar_footer_label.add_css_class("sidebar-footer")
        self.sidebar_box.append(self.sidebar_footer_label)

        self.main_split.append(self.sidebar_box)

        # Thin vertical divider
        divider = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        self.main_split.append(divider)

        # --- Right Content Pane (always visible & expanding) ---
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self.stack.add_named(self._build_overview_page(), "overview")
        self.stack.add_named(self._build_category_page("common"), "common")
        self.stack.add_named(self._build_category_page("system"), "system")
        self.stack.add_named(self._build_category_page("developer"), "developer")
        self.stack.add_named(self._build_large_files_page(), "large_files")
        self.stack.add_named(self._build_trash_page(), "trash")
        self.stack.add_named(self._build_disk_health_page(), "disk_health")
        self.stack.add_named(self._build_about_page(), "about")

        self.main_split.append(self.stack)

        self.nav_listbox.select_row(self.nav_rows["overview"])
        self.stack.set_visible_child_name("overview")

    def _wrap_scrolled_clamp(self, child: Gtk.Widget) -> Gtk.ScrolledWindow:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(860)
        clamp.set_margin_top(16)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(18)
        clamp.set_margin_end(18)
        clamp.set_child(child)
        scrolled.set_child(clamp)
        return scrolled

    # ==================== Page 1: Overview ====================

    def _build_overview_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        # Wise-style Summary Card
        summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        summary_card.add_css_class("card")
        summary_card.add_css_class("summary-card")
        box.append(summary_card)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        summary_card.append(top_row)

        metrics_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        metrics_box.set_hexpand(True)
        top_row.append(metrics_box)

        self.hero_label = Gtk.Label(label="0 B")
        self.hero_label.set_xalign(0.0)
        self.hero_label.add_css_class("hero-size")
        metrics_box.append(self.hero_label)

        self.status_label = Gtk.Label(label="")
        self.status_label.set_xalign(0.0)
        self.status_label.set_wrap(True)
        self.status_label.add_css_class("dim-label")
        metrics_box.append(self.status_label)

        buttons_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons_box.set_valign(Gtk.Align.CENTER)
        top_row.append(buttons_box)

        self.scan_button = Gtk.Button(label="Tara")
        self.scan_button.add_css_class("suggested-action")
        self.scan_button.add_css_class("pill")
        self.scan_button.connect("clicked", self._on_scan_clicked)
        buttons_box.append(self.scan_button)

        self.clean_button = Gtk.Button(label="Temizle")
        self.clean_button.add_css_class("destructive-action")
        self.clean_button.add_css_class("pill")
        self.clean_button.set_sensitive(False)
        self.clean_button.connect("clicked", self._on_clean_clicked)
        buttons_box.append(self.clean_button)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_fraction(0.0)
        summary_card.append(self.progress_bar)

        # Delete mode + quick select controls
        controls_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        summary_card.append(controls_row)

        self.delete_mode_label = Gtk.Label(label="Silme Modu:")
        self.delete_mode_label.add_css_class("dim-label")
        controls_row.append(self.delete_mode_label)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        mode_box.add_css_class("linked")
        controls_row.append(mode_box)

        self.mode_trash_btn = Gtk.ToggleButton(label="Çöp Kutusuna Taşı (Güvenli)")
        self.mode_trash_btn.set_active(True)
        self.mode_trash_btn.connect("toggled", self._on_delete_mode_changed, "trash")
        mode_box.append(self.mode_trash_btn)

        self.mode_perm_btn = Gtk.ToggleButton(label="Kalıcı Sil")
        self.mode_perm_btn.set_group(self.mode_trash_btn)
        self.mode_perm_btn.connect("toggled", self._on_delete_mode_changed, "permanent")
        mode_box.append(self.mode_perm_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        controls_row.append(spacer)

        self.btn_select_recommended = Gtk.Button(label="Önerilenleri Seç")
        self.btn_select_recommended.add_css_class("flat")
        self.btn_select_recommended.connect("clicked", self._on_select_recommended)
        controls_row.append(self.btn_select_recommended)

        self.btn_select_all = Gtk.Button(label="Tümünü Seç")
        self.btn_select_all.add_css_class("flat")
        self.btn_select_all.connect("clicked", self._on_select_all)
        controls_row.append(self.btn_select_all)

        self.btn_select_none = Gtk.Button(label="Seçimi Temizle")
        self.btn_select_none.add_css_class("flat")
        self.btn_select_none.connect("clicked", self._on_select_none)
        controls_row.append(self.btn_select_none)

        # Running App Warning Banner
        self.warning_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.warning_banner.add_css_class("warning-banner")
        self.warning_banner.set_visible(False)
        self.warning_banner.append(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self.warning_label = Gtk.Label(label="")
        self.warning_label.set_xalign(0.0)
        self.warning_label.set_wrap(True)
        self.warning_banner.append(self.warning_label)
        box.append(self.warning_banner)

        # --- Colored Horizontal Home Directory Usage Bar Card ---
        usage_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        usage_card.add_css_class("card")
        usage_card.add_css_class("summary-card")
        box.append(usage_card)

        self.home_usage_title_lbl = Gtk.Label(label="Ev Dizini Kullanımı")
        self.home_usage_title_lbl.set_xalign(0.0)
        self.home_usage_title_lbl.add_css_class("section-heading")
        usage_card.append(self.home_usage_title_lbl)

        self.home_usage_sub_lbl = Gtk.Label(label="")
        self.home_usage_sub_lbl.set_xalign(0.0)
        self.home_usage_sub_lbl.add_css_class("dim-label")
        usage_card.append(self.home_usage_sub_lbl)

        self.usage_bar_track = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.usage_bar_track.add_css_class("usage-bar-track")
        self.usage_bar_track.set_overflow(Gtk.Overflow.HIDDEN)
        self.usage_bar_track.set_hexpand(True)
        usage_card.append(self.usage_bar_track)

        self.seg_videos = Gtk.Box()
        self.seg_videos.add_css_class("bar-seg-videos")
        self.usage_bar_track.append(self.seg_videos)

        self.seg_downloads = Gtk.Box()
        self.seg_downloads.add_css_class("bar-seg-downloads")
        self.usage_bar_track.append(self.seg_downloads)

        self.seg_other = Gtk.Box()
        self.seg_other.add_css_class("bar-seg-other")
        self.usage_bar_track.append(self.seg_other)

        self.seg_free = Gtk.Box()
        self.seg_free.set_hexpand(True)
        self.usage_bar_track.append(self.seg_free)

        legend_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        usage_card.append(legend_row)

        self.legend_labels: Dict[str, Gtk.Label] = {}
        for key, dot_css in (
            ("videos", "dot-videos"),
            ("downloads", "dot-downloads"),
            ("other", "dot-other"),
            ("free", "dot-free"),
        ):
            item_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            dot = Gtk.Box()
            dot.add_css_class("legend-dot")
            dot.add_css_class(dot_css)
            dot.set_valign(Gtk.Align.CENTER)
            item_box.append(dot)
            lbl = Gtk.Label(label="")
            lbl.add_css_class("caption")
            item_box.append(lbl)
            legend_row.append(item_box)
            self.legend_labels[key] = lbl

        # --- Maintenance Center Card (Local History, Zero Telemetry) ---
        maint_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        maint_card.add_css_class("card")
        maint_card.add_css_class("summary-card")
        box.append(maint_card)

        maint_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        maint_col.set_hexpand(True)
        maint_card.append(maint_col)

        self.maint_title_lbl = Gtk.Label()
        self.maint_title_lbl.set_xalign(0.0)
        self.maint_title_lbl.add_css_class("section-heading")
        maint_col.append(self.maint_title_lbl)

        self.maint_stats_lbl = Gtk.Label()
        self.maint_stats_lbl.set_xalign(0.0)
        self.maint_stats_lbl.set_wrap(True)
        self.maint_stats_lbl.add_css_class("dim-label")
        maint_col.append(self.maint_stats_lbl)

        self.btn_export_history = Gtk.Button()
        self.btn_export_history.set_valign(Gtk.Align.CENTER)
        self.btn_export_history.add_css_class("pill")
        self.btn_export_history.connect("clicked", self._on_export_history_clicked)
        maint_card.append(self.btn_export_history)

        # --- Quick Category Overview Group ---
        self.overview_cats_group = Adw.PreferencesGroup()
        box.append(self.overview_cats_group)

        for cat_key, icon_name in (
            ("common", "edit-clear-all-symbolic"),
            ("system", "system-software-install-symbolic"),
            ("developer", "utilities-terminal-symbolic"),
        ):
            row = Adw.ActionRow()
            row.set_activatable(True)
            row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            row.connect("activated", self._on_overview_cat_activated, cat_key)
            self.overview_cats_group.add(row)
            self.overview_cat_rows[cat_key] = row

        return self._wrap_scrolled_clamp(box)

    def _update_home_usage_bar(self) -> None:
        total = self.home_usage.total_bytes
        track_w = max(480, self.usage_bar_track.get_width() or 680)
        if total <= 0:
            self.seg_videos.set_size_request(0, 16)
            self.seg_downloads.set_size_request(0, 16)
            self.seg_other.set_size_request(0, 16)
            return

        def seg_px(n: int) -> int:
            if n <= 0:
                return 0
            return max(4, int((n / total) * track_w))

        self.seg_videos.set_size_request(seg_px(self.home_usage.videos_bytes), 16)
        self.seg_downloads.set_size_request(seg_px(self.home_usage.downloads_bytes), 16)
        self.seg_other.set_size_request(seg_px(self.home_usage.other_used_bytes), 16)

    # ==================== Pages 2, 3, 4: Category Pages ====================

    def _build_category_page(self, cat_key: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_bar.set_halign(Gtk.Align.END)
        scan_btn = Gtk.Button(label="Tara")
        scan_btn.add_css_class("suggested-action")
        scan_btn.add_css_class("pill")
        scan_btn.connect("clicked", self._on_scan_clicked)
        action_bar.append(scan_btn)

        clean_btn = Gtk.Button(label="Temizle")
        clean_btn.add_css_class("destructive-action")
        clean_btn.add_css_class("pill")
        clean_btn.connect("clicked", self._on_clean_clicked)
        action_bar.append(clean_btn)
        box.append(action_bar)

        group = Adw.PreferencesGroup()
        self.category_groups[cat_key] = group
        box.append(group)

        # Store secondary buttons to keep labels/sensitivity synced
        if not hasattr(self, "extra_scan_buttons"):
            self.extra_scan_buttons: List[Gtk.Button] = []
            self.extra_clean_buttons: List[Gtk.Button] = []
        self.extra_scan_buttons.append(scan_btn)
        self.extra_clean_buttons.append(clean_btn)

        return self._wrap_scrolled_clamp(box)

    # ==================== Page 5: Large Files ====================

    def _build_large_files_page(self) -> Gtk.Widget:
        lf_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        lf_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        lf_card.add_css_class("card")
        lf_card.add_css_class("summary-card")
        lf_box.append(lf_card)

        lf_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        lf_card.append(lf_top)

        self.lf_status_label = Gtk.Label(label="")
        self.lf_status_label.set_xalign(0.0)
        self.lf_status_label.set_hexpand(True)
        self.lf_status_label.set_wrap(True)
        lf_top.append(self.lf_status_label)

        self.lf_threshold_label = Gtk.Label(label="Minimum Boyut:")
        self.lf_threshold_label.add_css_class("dim-label")
        lf_top.append(self.lf_threshold_label)

        self.lf_threshold_dropdown = Gtk.DropDown.new_from_strings(
            [f"{mb} MB+" for mb in THRESHOLD_MB_OPTIONS]
        )
        self.lf_threshold_dropdown.set_selected(1)
        lf_top.append(self.lf_threshold_dropdown)

        self.lf_scan_button = Gtk.Button(label="Tara")
        self.lf_scan_button.add_css_class("suggested-action")
        self.lf_scan_button.add_css_class("pill")
        self.lf_scan_button.connect("clicked", self._on_lf_scan_clicked)
        lf_top.append(self.lf_scan_button)

        self.lf_cancel_button = Gtk.Button(label="İptal")
        self.lf_cancel_button.add_css_class("destructive-action")
        self.lf_cancel_button.add_css_class("pill")
        self.lf_cancel_button.set_visible(False)
        self.lf_cancel_button.connect("clicked", self._on_lf_cancel_clicked)
        lf_top.append(self.lf_cancel_button)

        self.lf_progress = Gtk.ProgressBar()
        self.lf_progress.set_fraction(0.0)
        lf_card.append(self.lf_progress)

        # Filter, Search, Sort & Multi-Select Trash toolbar
        lf_filters = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lf_card.append(lf_filters)

        self.lf_search_entry = Gtk.SearchEntry()
        self.lf_search_entry.set_hexpand(True)
        self.lf_search_entry.connect("search-changed", lambda _e: self._render_large_files_report())
        lf_filters.append(self.lf_search_entry)

        self.lf_kind_dropdown = Gtk.DropDown.new_from_strings(KIND_FILTER_KEYS)
        self.lf_kind_dropdown.connect(
            "notify::selected", lambda _d, _p: self._render_large_files_report()
        )
        lf_filters.append(self.lf_kind_dropdown)

        self.lf_sort_dropdown = Gtk.DropDown.new_from_strings(["size", "newest", "oldest"])
        self.lf_sort_dropdown.connect(
            "notify::selected", lambda _d, _p: self._render_large_files_report()
        )
        lf_filters.append(self.lf_sort_dropdown)

        self.lf_trash_selected_btn = Gtk.Button()
        self.lf_trash_selected_btn.add_css_class("destructive-action")
        self.lf_trash_selected_btn.add_css_class("pill")
        self.lf_trash_selected_btn.set_sensitive(False)
        self.lf_trash_selected_btn.connect("clicked", self._on_lf_trash_selected_clicked)
        lf_filters.append(self.lf_trash_selected_btn)

        self.lf_dirs_group = Adw.PreferencesGroup()
        self.lf_dirs_group.set_visible(False)
        lf_box.append(self.lf_dirs_group)

        self.lf_files_group = Adw.PreferencesGroup()
        self.lf_files_group.set_visible(False)
        lf_box.append(self.lf_files_group)

        return self._wrap_scrolled_clamp(lf_box)

    # ==================== Page 6: Trash Manager ====================

    def _build_trash_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("card")
        card.add_css_class("summary-card")
        box.append(card)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        card.append(top)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_col.set_hexpand(True)
        top.append(text_col)

        self.trash_title_lbl = Gtk.Label()
        self.trash_title_lbl.set_xalign(0.0)
        self.trash_title_lbl.add_css_class("section-heading")
        text_col.append(self.trash_title_lbl)

        self.trash_summary_lbl = Gtk.Label()
        self.trash_summary_lbl.set_xalign(0.0)
        self.trash_summary_lbl.add_css_class("dim-label")
        text_col.append(self.trash_summary_lbl)

        self.trash_refresh_btn = Gtk.Button()
        self.trash_refresh_btn.set_valign(Gtk.Align.CENTER)
        self.trash_refresh_btn.add_css_class("pill")
        self.trash_refresh_btn.connect("clicked", lambda _b: self._refresh_trash_async())
        top.append(self.trash_refresh_btn)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.append(actions)

        self.trash_restore_btn = Gtk.Button()
        self.trash_restore_btn.add_css_class("suggested-action")
        self.trash_restore_btn.add_css_class("pill")
        self.trash_restore_btn.set_sensitive(False)
        self.trash_restore_btn.connect("clicked", self._on_trash_restore_clicked)
        actions.append(self.trash_restore_btn)

        self.trash_delete_btn = Gtk.Button()
        self.trash_delete_btn.add_css_class("destructive-action")
        self.trash_delete_btn.add_css_class("pill")
        self.trash_delete_btn.set_sensitive(False)
        self.trash_delete_btn.connect("clicked", self._on_trash_delete_clicked)
        actions.append(self.trash_delete_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        actions.append(spacer)

        self.trash_empty_btn = Gtk.Button()
        self.trash_empty_btn.add_css_class("destructive-action")
        self.trash_empty_btn.add_css_class("pill")
        self.trash_empty_btn.set_sensitive(False)
        self.trash_empty_btn.connect("clicked", self._on_trash_empty_clicked)
        actions.append(self.trash_empty_btn)

        self.trash_group = Adw.PreferencesGroup()
        box.append(self.trash_group)

        return self._wrap_scrolled_clamp(box)

    # ==================== Page 6: Disk Health (S.M.A.R.T.) ====================

    def _build_disk_health_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        header_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header_card.add_css_class("card")
        header_card.add_css_class("summary-card")
        box.append(header_card)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_col.set_hexpand(True)
        header_card.append(text_col)

        self.dh_title_lbl = Gtk.Label()
        self.dh_title_lbl.set_xalign(0.0)
        self.dh_title_lbl.add_css_class("section-heading")
        text_col.append(self.dh_title_lbl)

        self.dh_subtitle_lbl = Gtk.Label()
        self.dh_subtitle_lbl.set_xalign(0.0)
        self.dh_subtitle_lbl.set_wrap(True)
        self.dh_subtitle_lbl.add_css_class("dim-label")
        text_col.append(self.dh_subtitle_lbl)

        self.dh_refresh_btn = Gtk.Button(label="Yenile")
        self.dh_refresh_btn.set_valign(Gtk.Align.CENTER)
        self.dh_refresh_btn.add_css_class("pill")
        self.dh_refresh_btn.connect("clicked", lambda _b: self._refresh_disks_async())
        header_card.append(self.dh_refresh_btn)

        # Missing smartmontools notice card
        self.dh_missing_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.dh_missing_banner.add_css_class("info-banner")
        self.dh_missing_banner.set_visible(False)
        self.dh_missing_banner.append(
            Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        )
        self.dh_missing_lbl = Gtk.Label()
        self.dh_missing_lbl.set_xalign(0.0)
        self.dh_missing_lbl.set_wrap(True)
        self.dh_missing_lbl.set_selectable(True)
        self.dh_missing_banner.append(self.dh_missing_lbl)
        box.append(self.dh_missing_banner)

        self.dh_disks_group = Adw.PreferencesGroup()
        box.append(self.dh_disks_group)

        self.dh_disclaimer_lbl = Gtk.Label()
        self.dh_disclaimer_lbl.set_xalign(0.0)
        self.dh_disclaimer_lbl.set_wrap(True)
        self.dh_disclaimer_lbl.add_css_class("dim-label")
        box.append(self.dh_disclaimer_lbl)

        return self._wrap_scrolled_clamp(box)

    # ==================== Page 7: About & Safe Updater ====================

    def _build_about_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        # 1. App Info Card
        info_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        info_card.add_css_class("card")
        info_card.add_css_class("summary-card")
        box.append(info_card)

        svg_path = self._find_logo_svg()
        if svg_path:
            logo_img = Gtk.Image.new_from_file(svg_path)
            logo_img.set_pixel_size(76)
        else:
            logo_img = Gtk.Image.new_from_icon_name("tr.purgekit.PurgeKit")
            logo_img.set_pixel_size(76)
        logo_img.set_valign(Gtk.Align.START)
        info_card.append(logo_img)

        info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        info_col.set_hexpand(True)
        info_card.append(info_col)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        info_col.append(title_row)

        app_name_lbl = Gtk.Label(label="PurgeKit")
        app_name_lbl.add_css_class("hero-size")
        title_row.append(app_name_lbl)

        self.about_ver_badge = Gtk.Label()
        self.about_ver_badge.add_css_class("badge-pill")
        self.about_ver_badge.add_css_class("badge-admin")
        self.about_ver_badge.set_valign(Gtk.Align.CENTER)
        title_row.append(self.about_ver_badge)

        self.about_security_lbl = Gtk.Label()
        self.about_security_lbl.set_xalign(0.0)
        self.about_security_lbl.set_wrap(True)
        self.about_security_lbl.add_css_class("dim-label")
        info_col.append(self.about_security_lbl)

        links_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        info_col.append(links_row)

        self.about_github_btn = Gtk.LinkButton.new_with_label(GITHUB_REPO_URL, "GitHub Reposu")
        links_row.append(self.about_github_btn)

        self.about_releases_btn = Gtk.LinkButton.new_with_label(
            GITHUB_RELEASES_URL, "GitHub Releases"
        )
        links_row.append(self.about_releases_btn)

        # 2. Manual Update Check & Safe SHA-256 Updater Card
        upd_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        upd_card.add_css_class("card")
        upd_card.add_css_class("summary-card")
        box.append(upd_card)

        upd_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        upd_card.append(upd_top)

        upd_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        upd_text.set_hexpand(True)
        upd_top.append(upd_text)

        self.about_upd_title_lbl = Gtk.Label()
        self.about_upd_title_lbl.set_xalign(0.0)
        self.about_upd_title_lbl.add_css_class("section-heading")
        upd_text.append(self.about_upd_title_lbl)

        self.about_upd_desc_lbl = Gtk.Label()
        self.about_upd_desc_lbl.set_xalign(0.0)
        self.about_upd_desc_lbl.set_wrap(True)
        self.about_upd_desc_lbl.add_css_class("dim-label")
        upd_text.append(self.about_upd_desc_lbl)

        upd_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        upd_btns.set_valign(Gtk.Align.CENTER)
        upd_top.append(upd_btns)

        self.btn_check_updates = Gtk.Button()
        self.btn_check_updates.add_css_class("pill")
        self.btn_check_updates.connect("clicked", self._on_check_updates_clicked)
        upd_btns.append(self.btn_check_updates)

        self.btn_install_update = Gtk.Button()
        self.btn_install_update.add_css_class("suggested-action")
        self.btn_install_update.add_css_class("pill")
        self.btn_install_update.set_visible(False)
        self.btn_install_update.connect("clicked", self._on_install_update_clicked)
        upd_btns.append(self.btn_install_update)

        self.upd_status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.upd_status_row.set_visible(False)
        upd_card.append(self.upd_status_row)

        self.upd_status_badge = Gtk.Label()
        self.upd_status_badge.add_css_class("badge-pill")
        self.upd_status_row.append(self.upd_status_badge)

        self.btn_open_deb_dir = Gtk.Button()
        self.btn_open_deb_dir.add_css_class("flat")
        self.btn_open_deb_dir.set_visible(False)
        self.btn_open_deb_dir.connect(
            "clicked",
            lambda _b: self._on_open_folder(_b, self.downloaded_deb_dir or ""),
        )
        self.upd_status_row.append(self.btn_open_deb_dir)

        # 3. Release Notes Card
        notes_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        notes_card.add_css_class("card")
        notes_card.add_css_class("summary-card")
        box.append(notes_card)

        self.about_notes_title_lbl = Gtk.Label()
        self.about_notes_title_lbl.set_xalign(0.0)
        self.about_notes_title_lbl.add_css_class("section-heading")
        notes_card.append(self.about_notes_title_lbl)

        self.about_notes_desc_lbl = Gtk.Label()
        self.about_notes_desc_lbl.set_xalign(0.0)
        self.about_notes_desc_lbl.add_css_class("dim-label")
        notes_card.append(self.about_notes_desc_lbl)

        notes_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        notes_frame.add_css_class("notes-box")
        notes_card.append(notes_frame)

        self.release_notes_label = Gtk.Label()
        self.release_notes_label.set_xalign(0.0)
        self.release_notes_label.set_wrap(True)
        self.release_notes_label.set_selectable(True)
        notes_frame.append(self.release_notes_label)

        return self._wrap_scrolled_clamp(box)

    # ==================== Catalog & Initial Data ====================

    def _load_catalog(self) -> None:
        try:
            catalog = self.backend.list_catalog()
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))
            return

        for item in catalog:
            self.items[item.id] = item
            group = self.category_groups.get(item.category)
            if group is None:
                continue

            row = Adw.ActionRow()
            check = Gtk.CheckButton()
            check.set_active(item.selected)
            check.set_valign(Gtk.Align.CENTER)
            check.connect("toggled", self._on_item_toggled, item.id)
            row.add_prefix(check)
            row.set_activatable_widget(check)

            suffix_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            suffix_box.set_valign(Gtk.Align.CENTER)

            admin_badge: Optional[Gtk.Label] = None
            if item.requires_admin:
                suffix_box.append(Gtk.Image.new_from_icon_name("changes-prevent-symbolic"))
                admin_badge = Gtk.Label()
                admin_badge.add_css_class("badge-pill")
                admin_badge.add_css_class("badge-admin")
                suffix_box.append(admin_badge)

            risk_badge = Gtk.Label()
            risk_badge.add_css_class("badge-pill")
            risk_badge.add_css_class("badge-safe" if item.risk == "safe" else "badge-caution")
            suffix_box.append(risk_badge)

            size_label = Gtk.Label()
            size_label.set_xalign(1.0)
            size_label.add_css_class("size-label")
            size_label.add_css_class("dim-label")
            suffix_box.append(size_label)

            row.add_suffix(suffix_box)
            group.add(row)

            self.row_widgets[item.id] = ItemRowWidgets(
                row=row,
                check=check,
                risk_badge=risk_badge,
                admin_badge=admin_badge,
                size_label=size_label,
            )

    def _load_initial_async_data(self) -> None:
        def worker() -> None:
            try:
                usage = self.backend.compute_home_usage()
                GLib.idle_add(self._on_home_usage_loaded, usage)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()
        self._refresh_disks_async()
        self._refresh_trash_async()

    def _on_home_usage_loaded(self, usage: HomeUsageSummary) -> bool:
        self.home_usage = usage
        self._refresh_home_usage_labels()
        self._update_home_usage_bar()
        return False

    def _refresh_home_usage_labels(self) -> None:
        u = self.home_usage
        used = max(0, u.total_bytes - u.free_bytes)
        self.home_usage_sub_lbl.set_label(
            self.tr.t(
                "home_usage_subtitle",
                used=format_bytes(used),
                total=format_bytes(u.total_bytes),
                free=format_bytes(u.free_bytes),
            )
        )
        self.legend_labels["videos"].set_label(
            f"{self.tr.t('usage_videos')}: {format_bytes(u.videos_bytes)}"
        )
        self.legend_labels["downloads"].set_label(
            f"{self.tr.t('usage_downloads')}: {format_bytes(u.downloads_bytes)}"
        )
        self.legend_labels["other"].set_label(
            f"{self.tr.t('usage_other')}: {format_bytes(u.other_used_bytes)}"
        )
        self.legend_labels["free"].set_label(
            f"{self.tr.t('usage_free')}: {format_bytes(u.free_bytes)}"
        )

    # ==================== Translations ====================

    def _apply_translations(self) -> None:
        self.set_title(self.tr.t("app_title"))
        self.sidebar_footer_label.set_label(self.tr.t("sidebar_footer", ver=__version__))

        for page_id, label_key, _icon in NAV_PAGES:
            self.nav_labels[page_id].set_label(self.tr.t(label_key))

        self._update_header_title()

        self.lang_button.set_label(self.tr.lang.upper())
        self.lang_button.set_tooltip_text(self.tr.t("btn_lang_tooltip"))
        self.theme_button.set_tooltip_text(self.tr.t("btn_theme_tooltip"))

        scan_lbl = self.tr.t("btn_scanning") if self.busy else self.tr.t("btn_scan")
        clean_lbl = self.tr.t("btn_cleaning") if self.busy else self.tr.t("btn_clean")
        self.scan_button.set_label(scan_lbl)
        self.clean_button.set_label(clean_lbl)
        for b in self.extra_scan_buttons:
            b.set_label(scan_lbl)
        for b in self.extra_clean_buttons:
            b.set_label(clean_lbl)

        self.delete_mode_label.set_label(self.tr.t("delete_mode_label"))
        self.mode_trash_btn.set_label(self.tr.t("mode_trash"))
        self.mode_perm_btn.set_label(self.tr.t("mode_permanent"))
        self.btn_select_recommended.set_label(self.tr.t("btn_select_recommended"))
        self.btn_select_all.set_label(self.tr.t("btn_select_all"))
        self.btn_select_none.set_label(self.tr.t("btn_select_none"))

        self.home_usage_title_lbl.set_label(self.tr.t("home_usage_title"))
        self._refresh_home_usage_labels()

        self.maint_title_lbl.set_label(self.tr.t("maint_title"))
        self.btn_export_history.set_label(self.tr.t("maint_btn_export"))
        self._refresh_maintenance_card()

        self.overview_cats_group.set_title(self.tr.t("overview_categories_title"))
        self.overview_cats_group.set_description(self.tr.t("overview_categories_desc"))

        for cat_key, group in self.category_groups.items():
            group.set_title(self.tr.t(f"cat_{cat_key}_title"))
            group.set_description(self.tr.t(f"cat_{cat_key}_desc"))

        for item_id, item in self.items.items():
            widgets = self.row_widgets[item_id]
            widgets.row.set_title(self.tr.t(f"item_{item_id}_title"))
            desc = self.tr.t(f"item_{item_id}_desc")
            if item.running_processes:
                warn = self.tr.t(
                    "running_app_row_warn", apps=", ".join(item.running_processes)
                )
                widgets.row.set_subtitle(f"{desc}  •  ⚠ {warn}")
            else:
                widgets.row.set_subtitle(desc)

            widgets.risk_badge.set_label(
                self.tr.t("badge_safe")
                if item.risk == "safe"
                else self.tr.t("badge_caution")
            )
            if widgets.admin_badge is not None:
                widgets.admin_badge.set_label(self.tr.t("badge_admin"))

            if item.scanned:
                widgets.size_label.set_label(
                    self.tr.t(
                        "files_count",
                        size=format_bytes(item.bytes),
                        files=item.files,
                    )
                )
            else:
                widgets.size_label.set_label(self.tr.t("not_scanned"))

        # Large Files page
        self.lf_threshold_label.set_label(self.tr.t("lf_threshold_label"))
        self.lf_scan_button.set_label(
            self.tr.t("btn_scanning") if self.lf_busy else self.tr.t("btn_scan")
        )
        self.lf_cancel_button.set_label(self.tr.t("lf_btn_cancel"))
        self.lf_search_entry.set_placeholder_text(self.tr.t("lf_search_placeholder"))
        self.lf_trash_selected_btn.set_label(self.tr.t("lf_btn_trash_selected"))
        kind_labels = [
            self.tr.t("lf_filter_all") if k == "all" else self.tr.t(f"kind_{k}")
            for k in KIND_FILTER_KEYS
        ]
        sel_kind = self.lf_kind_dropdown.get_selected()
        self.lf_kind_dropdown.set_model(Gtk.StringList.new(kind_labels))
        self.lf_kind_dropdown.set_selected(sel_kind)

        sort_labels = [
            self.tr.t("lf_sort_size"),
            self.tr.t("lf_sort_newest"),
            self.tr.t("lf_sort_oldest"),
        ]
        sel_sort = self.lf_sort_dropdown.get_selected()
        self.lf_sort_dropdown.set_model(Gtk.StringList.new(sort_labels))
        self.lf_sort_dropdown.set_selected(sel_sort)

        self.lf_dirs_group.set_title(self.tr.t("lf_top_dirs_title"))
        self.lf_dirs_group.set_description(self.tr.t("lf_top_dirs_desc"))
        self.lf_files_group.set_title(self.tr.t("lf_files_title"))
        self.lf_files_group.set_description(self.tr.t("lf_files_desc"))
        if self.lf_report is None and not self.lf_busy:
            self.lf_status_label.set_label(self.tr.t("lf_idle"))
        elif self.lf_report is not None and not self.lf_busy:
            self._render_large_files_report()

        # Trash Manager page
        self.trash_title_lbl.set_label(self.tr.t("trash_title"))
        self.trash_refresh_btn.set_label(self.tr.t("btn_refresh"))
        self.trash_restore_btn.set_label(self.tr.t("trash_btn_restore"))
        self.trash_delete_btn.set_label(self.tr.t("trash_btn_delete"))
        self.trash_empty_btn.set_label(self.tr.t("trash_btn_empty"))
        self._render_trash_list()

        # Disk Health page
        self.dh_title_lbl.set_label(self.tr.t("dh_title"))
        self.dh_subtitle_lbl.set_label(self.tr.t("dh_subtitle"))
        self.dh_refresh_btn.set_label(self.tr.t("btn_refresh"))
        self.dh_disclaimer_lbl.set_label(self.tr.t("dh_disclaimer"))
        self.dh_missing_lbl.set_label(
            f"{self.tr.t('dh_missing_title')}: {self.tr.t('dh_missing_desc')}"
        )
        self._render_disks_list()

        # About & Updater page
        self.about_ver_badge.set_label(self.tr.t("about_version_badge", ver=__version__))
        self.about_security_lbl.set_label(self.tr.t("about_security_summary"))
        self.about_github_btn.set_label(self.tr.t("about_github_btn"))
        self.about_releases_btn.set_label(self.tr.t("about_releases_btn"))
        self.about_upd_title_lbl.set_label(self.tr.t("about_update_title"))
        self.about_upd_desc_lbl.set_label(self.tr.t("about_update_desc"))
        self.btn_check_updates.set_label(self.tr.t("about_btn_check"))
        self.btn_install_update.set_label(self.tr.t("about_btn_update"))
        self.btn_open_deb_dir.set_label(self.tr.t("about_open_folder"))
        self.about_notes_title_lbl.set_label(self.tr.t("about_notes_title"))
        self.about_notes_desc_lbl.set_label(self.tr.t("about_notes_desc"))

        if self.latest_release and self.latest_release.body:
            self.release_notes_label.set_label(self.latest_release.body)
        else:
            self.release_notes_label.set_label(
                LOCAL_RELEASE_NOTES_TR if self.tr.lang == "tr" else LOCAL_RELEASE_NOTES_EN
            )

        self._refresh_summary()

    def _update_header_title(self) -> None:
        key_map = {pid: lkey for pid, lkey, _ in NAV_PAGES}
        lkey = key_map.get(self.current_page, "app_title")
        self.page_title_widget.set_title(self.tr.t(lkey))
        self.page_title_widget.set_subtitle(self.tr.t("app_subtitle"))

    def _refresh_summary(self) -> None:
        if self.busy:
            return

        selected_items = [i for i in self.items.values() if i.selected]
        running_apps = sorted(
            {app for item in self.items.values() for app in item.running_processes}
        )
        if running_apps:
            self.warning_label.set_label(
                self.tr.t("running_app_banner", apps=", ".join(running_apps))
            )
            self.warning_banner.set_visible(True)
        else:
            self.warning_banner.set_visible(False)

        # Update category overview rows
        for cat_key, row in self.overview_cat_rows.items():
            cat_items = [i for i in self.items.values() if i.category == cat_key]
            row.set_title(self.tr.t(f"cat_{cat_key}_title"))
            if self.has_scanned:
                cat_bytes = sum(i.bytes for i in cat_items)
                cat_files = sum(i.files for i in cat_items)
                row.set_subtitle(
                    f"{self.tr.t(f'cat_{cat_key}_desc')}  •  {self.tr.t('files_count', size=format_bytes(cat_bytes), files=cat_files)}"
                )
            else:
                row.set_subtitle(self.tr.t(f"cat_{cat_key}_desc"))

        if not self.has_scanned:
            self.hero_label.set_label("0 B")
            self.status_label.set_label(self.tr.t("summary_idle"))
            self._set_clean_buttons_sensitive(False)
            return

        total_bytes = sum(i.bytes for i in selected_items)
        total_files = sum(i.files for i in selected_items)
        self.hero_label.set_label(format_bytes(total_bytes))

        if total_bytes > 0 or total_files > 0:
            self.status_label.set_label(
                self.tr.t(
                    "summary_can_free",
                    size=format_bytes(total_bytes),
                    files=total_files,
                )
            )
            self._set_clean_buttons_sensitive(True)
        else:
            self.status_label.set_label(self.tr.t("summary_nothing"))
            self._set_clean_buttons_sensitive(False)

    def _set_clean_buttons_sensitive(self, sensitive: bool) -> None:
        self.clean_button.set_sensitive(sensitive)
        for b in self.extra_clean_buttons:
            b.set_sensitive(sensitive)

    # ==================== Navigation & Theme/Lang ====================

    def _on_nav_row_selected(
        self, _listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]
    ) -> None:
        if row is None:
            return
        page_id = getattr(row, "page_id", "overview")
        self.current_page = page_id
        self.stack.set_visible_child_name(page_id)
        self._update_header_title()

    def _on_overview_cat_activated(self, _row: Adw.ActionRow, cat_key: str) -> None:
        if cat_key in self.nav_rows:
            self.nav_listbox.select_row(self.nav_rows[cat_key])

    def _on_toggle_language(self, _button: Gtk.Button) -> None:
        self.tr.toggle()
        self._apply_translations()

    def _on_toggle_theme(self, _button: Gtk.Button) -> None:
        self.is_dark = not self.is_dark
        style_mgr = Adw.StyleManager.get_default()
        if self.is_dark:
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            self.theme_button.set_icon_name("weather-clear-symbolic")
        else:
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            self.theme_button.set_icon_name("weather-clear-night-symbolic")

    def _on_delete_mode_changed(self, btn: Gtk.ToggleButton, mode: str) -> None:
        if btn.get_active():
            self.delete_mode = mode

    def _on_select_recommended(self, _button: Gtk.Button) -> None:
        for item_id, item in self.items.items():
            self.row_widgets[item_id].check.set_active(item.default_selected)

    def _on_select_all(self, _button: Gtk.Button) -> None:
        for item_id in self.items:
            self.row_widgets[item_id].check.set_active(True)

    def _on_select_none(self, _button: Gtk.Button) -> None:
        for item_id in self.items:
            self.row_widgets[item_id].check.set_active(False)

    def _on_item_toggled(self, check: Gtk.CheckButton, item_id: str) -> None:
        if item_id in self.items:
            self.items[item_id].selected = check.get_active()
            self._refresh_summary()

    # ==================== Cleaner Scan & Clean ====================

    def _set_busy(self, busy: bool, status_key: Optional[str] = None) -> None:
        self.busy = busy
        self.scan_button.set_sensitive(not busy)
        for b in self.extra_scan_buttons:
            b.set_sensitive(not busy)
        self._set_clean_buttons_sensitive(False if busy else self.has_scanned)
        self.btn_select_recommended.set_sensitive(not busy)
        self.btn_select_all.set_sensitive(not busy)
        self.btn_select_none.set_sensitive(not busy)
        for widgets in self.row_widgets.values():
            widgets.check.set_sensitive(not busy)

        if busy:
            self.progress_bar.pulse()
            if status_key:
                self.status_label.set_label(self.tr.t(status_key))
            GLib.timeout_add(120, self._pulse_progress)
        else:
            self.progress_bar.set_fraction(1.0 if self.has_scanned else 0.0)
        self._apply_translations()

    def _pulse_progress(self) -> bool:
        if not self.busy:
            return False
        self.progress_bar.pulse()
        return True

    def _on_scan_clicked(self, _button: Gtk.Button) -> None:
        if self.busy:
            return
        self._set_busy(True, "summary_scanning")

        def worker() -> None:
            try:
                results = self.backend.scan_all()
                GLib.idle_add(self._on_scan_complete, results, None)
            except Exception as exc:
                GLib.idle_add(self._on_scan_complete, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_scan_complete(
        self, results: Optional[Dict[str, dict]], error: Optional[str]
    ) -> bool:
        if error:
            self._set_busy(False)
            self._show_toast(self.tr.t("toast_error", err=error))
            return False

        assert results is not None
        for item_id, item in self.items.items():
            entry = results.get(item_id)
            if entry:
                item.bytes = int(entry.get("bytes", 0))
                item.files = int(entry.get("files", 0))
                item.skipped_symlinks = int(entry.get("skipped_symlinks", 0))
                item.running_processes = list(entry.get("running_processes", []))
                item.errors = list(entry.get("errors", []))
                item.scanned = True

        self.has_scanned = True
        total_bytes = sum(i.bytes for i in self.items.values())
        total_files = sum(i.files for i in self.items.values())
        self.state_store.record_scan_event(total_bytes, total_files)
        self._set_busy(False)
        return False

    def _on_clean_clicked(self, _button: Gtk.Button) -> None:
        if self.busy or not self.has_scanned:
            return

        selected = [i for i in self.items.values() if i.selected and (i.bytes > 0 or i.files > 0)]
        if not selected:
            return

        admin_items = [i for i in selected if i.requires_admin]
        total_bytes = sum(i.bytes for i in selected)
        mode_text = self.tr.t(
            "mode_trash" if self.delete_mode == "trash" else "mode_permanent"
        )

        if admin_items:
            body = self.tr.t(
                "confirm_body_with_admin",
                count=len(selected),
                admin_count=len(admin_items),
                size=format_bytes(total_bytes),
                mode=mode_text,
            )
        else:
            body = self.tr.t(
                "confirm_body_user_only",
                count=len(selected),
                size=format_bytes(total_bytes),
                mode=mode_text,
            )

        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=self.tr.t("confirm_title"),
            body=body,
        )
        dialog.add_response("cancel", self.tr.t("confirm_cancel"))
        dialog.add_response("clean", self.tr.t("confirm_proceed"))
        dialog.set_response_appearance("clean", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_confirm_response, selected)
        dialog.present()

    def _on_confirm_response(
        self,
        _dialog: Adw.MessageDialog,
        response: str,
        selected: List[CleanerItemState],
    ) -> None:
        if response != "clean":
            return

        user_ids = [i.id for i in selected if not i.requires_admin]
        admin_ids = [i.id for i in selected if i.requires_admin]
        mode = self.delete_mode

        self._set_busy(True, "summary_cleaning")

        def worker() -> None:
            try:
                summary = self.backend.clean_selected(user_ids, admin_ids, delete_mode=mode)
                fresh_scan = self.backend.scan_all()
                usage = self.backend.compute_home_usage()
                GLib.idle_add(self._on_clean_complete, summary, fresh_scan, usage, None)
            except Exception as exc:
                GLib.idle_add(self._on_clean_complete, None, None, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_clean_complete(
        self,
        summary: Optional[CleanSummary],
        fresh_scan: Optional[Dict[str, dict]],
        usage: Optional[HomeUsageSummary],
        error: Optional[str],
    ) -> bool:
        if error:
            self._set_busy(False)
            self._show_toast(self.tr.t("toast_error", err=error))
            return False

        if fresh_scan:
            for item_id, item in self.items.items():
                entry = fresh_scan.get(item_id)
                if entry:
                    item.bytes = int(entry.get("bytes", 0))
                    item.files = int(entry.get("files", 0))
                    item.running_processes = list(entry.get("running_processes", []))
                    item.scanned = True

        if usage:
            self.home_usage = usage
            self._update_home_usage_bar()

        self._set_busy(False)

        if summary:
            failed = len(summary.errors) + len(summary.skipped_running) + (
                1 if summary.auth_cancelled else 0
            )
            self.state_store.record_clean_event(
                summary.freed_bytes,
                summary.deleted_files,
                failed,
                summary.delete_mode,
            )
            self._refresh_maintenance_card()
            self._refresh_trash_async()
            self._show_result_summary_dialog(summary)

        return False

    def _refresh_maintenance_card(self) -> None:
        st = self.state_store.load_maintenance_state()
        never = self.tr.t("maint_never")
        last_scan = st.get("last_scan_utc") or never
        last_clean = st.get("last_clean_utc") or never
        self.maint_stats_lbl.set_label(
            self.tr.t(
                "maint_stats",
                last_scan=last_scan,
                last_clean=last_clean,
                files=st.get("total_cleaned_files", 0),
                size=format_bytes(int(st.get("total_freed_bytes", 0))),
                failed=st.get("total_failed_ops", 0),
            )
        )

    def _on_export_history_clicked(self, _btn: Gtk.Button) -> None:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = Path.home() / f"purgekit-history-{stamp}.json"
        try:
            self.state_store.export_all_history(dest)
            self._show_toast(self.tr.t("maint_exported_toast", path=str(dest)))
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))

    def _show_result_summary_dialog(self, summary: CleanSummary) -> None:
        issue_parts: List[str] = []
        if summary.auth_cancelled:
            issue_parts.append(self.tr.t("toast_auth_cancelled"))
        if summary.skipped_running:
            issue_parts.append(
                self.tr.t("toast_skipped_running", apps=", ".join(summary.skipped_running))
            )
        if summary.errors:
            issue_parts.append("; ".join(summary.errors[:3]))

        issues_str = " | ".join(issue_parts) if issue_parts else self.tr.t("result_no_issues")
        mode_text = self.tr.t(
            "mode_trash" if summary.delete_mode == "trash" else "mode_permanent"
        )

        body = self.tr.t(
            "result_body",
            size=format_bytes(summary.freed_bytes),
            files=summary.deleted_files,
            mode=mode_text,
            issues=issues_str,
        )

        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=self.tr.t("result_title"),
            body=body,
        )
        dialog.add_response("ok", self.tr.t("result_ok"))
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.present()

    # ==================== Large Files (Cancellable + Filter/Sort/Multi-Select) ====================

    def _on_lf_scan_clicked(self, _button: Gtk.Button) -> None:
        if self.lf_busy:
            return
        idx = self.lf_threshold_dropdown.get_selected()
        min_mb = THRESHOLD_MB_OPTIONS[idx] if 0 <= idx < len(THRESHOLD_MB_OPTIONS) else 100

        self.lf_busy = True
        self.lf_cancel_event = threading.Event()
        cancel_ev = self.lf_cancel_event
        self.lf_scan_button.set_sensitive(False)
        self.lf_scan_button.set_label(self.tr.t("btn_scanning"))
        self.lf_cancel_button.set_visible(True)
        self.lf_status_label.set_label(self.tr.t("lf_scanning"))
        self.lf_progress.pulse()
        GLib.timeout_add(120, self._pulse_lf_progress)

        def on_prog(scanned: int, found: int, inaccessible: int) -> None:
            GLib.idle_add(self._on_lf_progress_update, scanned, found, inaccessible)

        def worker() -> None:
            try:
                report = self.backend.scan_large_files(
                    min_mb=min_mb, on_progress=on_prog, cancel_event=cancel_ev
                )
                GLib.idle_add(
                    self._on_lf_scan_complete, report, cancel_ev.is_set(), None
                )
            except Exception as exc:
                GLib.idle_add(self._on_lf_scan_complete, None, False, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_lf_cancel_clicked(self, _button: Gtk.Button) -> None:
        if self.lf_cancel_event is not None:
            self.lf_cancel_event.set()

    def _on_lf_progress_update(self, scanned: int, found: int, inaccessible: int) -> bool:
        if self.lf_busy:
            self.lf_status_label.set_label(
                self.tr.t(
                    "lf_progress",
                    scanned=scanned,
                    found=found,
                    inaccessible=inaccessible,
                )
            )
        return False

    def _pulse_lf_progress(self) -> bool:
        if not self.lf_busy:
            return False
        self.lf_progress.pulse()
        return True

    def _on_lf_scan_complete(
        self,
        report: Optional[LargeFilesReport],
        cancelled: bool,
        error: Optional[str],
    ) -> bool:
        self.lf_busy = False
        self.lf_cancel_event = None
        self.lf_scan_button.set_sensitive(True)
        self.lf_scan_button.set_label(self.tr.t("btn_scan"))
        self.lf_cancel_button.set_visible(False)
        self.lf_progress.set_fraction(0.0 if cancelled else 1.0)

        if cancelled:
            self.lf_status_label.set_label(self.tr.t("lf_cancelled"))
            return False
        if error:
            self._show_toast(self.tr.t("toast_error", err=error))
            return False

        self.lf_report = report
        self._render_large_files_report()
        return False

    def _clear_group_rows(
        self, group: Adw.PreferencesGroup, tracked: List[Gtk.Widget]
    ) -> None:
        for w in tracked:
            group.remove(w)
        tracked.clear()

    def _render_large_files_report(self) -> None:
        report = self.lf_report
        if report is None:
            return

        home_str = str(Path.home())
        self._clear_group_rows(self.lf_dirs_group, self.lf_dir_rows)
        self._clear_group_rows(self.lf_files_group, self.lf_file_rows)

        if report.files:
            self.lf_status_label.set_label(
                self.tr.t(
                    "lf_summary",
                    count=len(report.files),
                    scanned=report.scanned_files,
                    inaccessible=report.inaccessible_count,
                    symlinks=report.skipped_symlinks,
                )
            )
        else:
            self.lf_status_label.set_label(self.tr.t("lf_empty"))

        self.lf_dirs_group.set_visible(bool(report.top_dirs))
        for d in report.top_dirs[:8]:
            row = Adw.ActionRow()
            row.set_title(d.name)
            rel_path = d.path.replace(home_str, "~", 1)
            row.set_subtitle(
                f"{rel_path}  •  {self.tr.t('files_count', size=format_bytes(d.size_bytes), files=d.file_count)}"
            )
            open_btn = Gtk.Button(label=self.tr.t("lf_btn_open_folder"))
            open_btn.set_valign(Gtk.Align.CENTER)
            open_btn.add_css_class("flat")
            open_btn.connect("clicked", self._on_open_folder, d.path)
            row.add_suffix(open_btn)
            self.lf_dirs_group.add(row)
            self.lf_dir_rows.append(row)

        # Apply search, kind filter, and sort
        query = self.lf_search_entry.get_text().strip().lower()
        kind_idx = self.lf_kind_dropdown.get_selected()
        kind_filter = (
            KIND_FILTER_KEYS[kind_idx] if 0 <= kind_idx < len(KIND_FILTER_KEYS) else "all"
        )
        sort_idx = self.lf_sort_dropdown.get_selected()

        filtered = [
            f
            for f in report.files
            if (kind_filter == "all" or f.kind == kind_filter)
            and (not query or query in f.name.lower() or query in f.path.lower())
        ]
        if sort_idx == 1:
            filtered.sort(key=lambda x: x.modified_epoch, reverse=True)
        elif sort_idx == 2:
            filtered.sort(key=lambda x: x.modified_epoch)
        else:
            filtered.sort(key=lambda x: x.size_bytes, reverse=True)

        self.lf_files_group.set_visible(bool(filtered))
        for f in filtered:
            row = Adw.ActionRow()
            check = Gtk.CheckButton()
            check.set_active(f.selected)
            check.set_valign(Gtk.Align.CENTER)
            check.connect("toggled", self._on_lf_item_toggled, f)
            row.add_prefix(check)

            row.set_title(f.name)
            rel_path = f.path.replace(home_str, "~", 1)
            row.set_subtitle(rel_path)

            suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            suffix.set_valign(Gtk.Align.CENTER)

            kind_badge = Gtk.Label(label=self.tr.t(f"kind_{f.kind}"))
            kind_badge.add_css_class("badge-pill")
            kind_badge.add_css_class("badge-kind")
            suffix.append(kind_badge)

            size_lbl = Gtk.Label(label=format_bytes(f.size_bytes))
            size_lbl.add_css_class("size-label")
            size_lbl.set_xalign(1.0)
            suffix.append(size_lbl)

            open_btn = Gtk.Button(icon_name="folder-open-symbolic")
            open_btn.set_tooltip_text(self.tr.t("lf_btn_open_folder"))
            open_btn.add_css_class("flat")
            open_btn.connect("clicked", self._on_open_folder, str(Path(f.path).parent))
            suffix.append(open_btn)

            trash_btn = Gtk.Button(icon_name="user-trash-symbolic")
            trash_btn.set_tooltip_text(self.tr.t("lf_btn_trash"))
            trash_btn.add_css_class("flat")
            trash_btn.connect("clicked", self._on_trash_large_file, f, row)
            suffix.append(trash_btn)

            row.add_suffix(suffix)
            self.lf_files_group.add(row)
            self.lf_file_rows.append(row)

        self._refresh_lf_trash_selected_btn()

    def _on_lf_item_toggled(self, check: Gtk.CheckButton, item: LargeFileItem) -> None:
        item.selected = check.get_active()
        self._refresh_lf_trash_selected_btn()

    def _refresh_lf_trash_selected_btn(self) -> None:
        has_sel = bool(self.lf_report and any(f.selected for f in self.lf_report.files))
        self.lf_trash_selected_btn.set_sensitive(has_sel)

    def _on_lf_trash_selected_clicked(self, _btn: Gtk.Button) -> None:
        if not self.lf_report:
            return
        targets = [f for f in self.lf_report.files if f.selected]
        if not targets:
            return
        moved_bytes = 0
        moved_count = 0
        for item in targets:
            try:
                moved_bytes += self.backend.trash_file(item.path)
                moved_count += 1
                self.lf_report.files.remove(item)
            except Exception as exc:
                self._show_toast(self.tr.t("toast_error", err=str(exc)))
        self._render_large_files_report()
        self._refresh_trash_async()
        if moved_count:
            self._show_toast(
                self.tr.t(
                    "toast_file_trashed",
                    name=f"{moved_count}",
                    size=format_bytes(moved_bytes),
                )
            )

    # ==================== Trash Manager ====================

    def _refresh_trash_async(self) -> None:
        def worker() -> None:
            try:
                rep = self.backend.list_trash()
                GLib.idle_add(self._on_trash_loaded, rep, None)
            except Exception as exc:
                GLib.idle_add(self._on_trash_loaded, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_trash_loaded(
        self, rep: Optional[TrashListReport], error: Optional[str]
    ) -> bool:
        if error:
            self._show_toast(self.tr.t("toast_error", err=error))
            return False
        assert rep is not None
        self.trash_report = rep
        self._render_trash_list()
        return False

    def _render_trash_list(self) -> None:
        self._clear_group_rows(self.trash_group, self.trash_rows)
        rep = self.trash_report
        self.trash_summary_lbl.set_label(
            self.tr.t(
                "trash_summary",
                count=rep.total_items,
                size=format_bytes(rep.total_bytes),
            )
        )
        self.trash_empty_btn.set_sensitive(rep.total_items > 0)

        if not rep.items:
            row = Adw.ActionRow()
            row.set_title(self.tr.t("trash_empty_state"))
            self.trash_group.add(row)
            self.trash_rows.append(row)
            self._refresh_trash_action_buttons()
            return

        home_str = str(Path.home())
        for item in rep.items:
            row = Adw.ActionRow()
            check = Gtk.CheckButton()
            check.set_active(item.selected)
            check.set_valign(Gtk.Align.CENTER)
            check.connect("toggled", self._on_trash_item_toggled, item)
            row.add_prefix(check)
            row.set_activatable_widget(check)

            row.set_title(item.name)
            if item.has_valid_info:
                orig_disp = item.original_path.replace(home_str, "~", 1)
                row.set_subtitle(f"{orig_disp}  •  {item.deletion_date}")
            else:
                row.set_subtitle(f"⚠ {self.tr.t('trash_missing_info')}")

            size_lbl = Gtk.Label(label=format_bytes(item.size_bytes))
            size_lbl.add_css_class("size-label")
            size_lbl.set_xalign(1.0)
            row.add_suffix(size_lbl)

            self.trash_group.add(row)
            self.trash_rows.append(row)

        self._refresh_trash_action_buttons()

    def _on_trash_item_toggled(self, check: Gtk.CheckButton, item: TrashEntry) -> None:
        item.selected = check.get_active()
        self._refresh_trash_action_buttons()

    def _refresh_trash_action_buttons(self) -> None:
        selected = [i for i in self.trash_report.items if i.selected]
        self.trash_restore_btn.set_sensitive(any(i.has_valid_info for i in selected))
        self.trash_delete_btn.set_sensitive(bool(selected))

    def _on_trash_restore_clicked(self, _btn: Gtk.Button) -> None:
        names = [i.name for i in self.trash_report.items if i.selected and i.has_valid_info]
        if not names:
            return
        try:
            res = self.backend.restore_trash(names)
            self._show_toast(
                self.tr.t("trash_restored_toast", count=res.get("processed", 0))
            )
            for err in res.get("errors", [])[:2]:
                self._show_toast(self.tr.t("toast_error", err=err))
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))
        self._refresh_trash_async()

    def _on_trash_delete_clicked(self, _btn: Gtk.Button) -> None:
        names = [i.name for i in self.trash_report.items if i.selected]
        if not names:
            return
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=self.tr.t("trash_confirm_delete_title"),
            body=self.tr.t("trash_confirm_delete_body", count=len(names)),
        )
        dialog.add_response("cancel", self.tr.t("confirm_cancel"))
        dialog.add_response("delete", self.tr.t("trash_btn_delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", self._on_trash_delete_confirmed, names)
        dialog.present()

    def _on_trash_delete_confirmed(
        self, _dlg: Adw.MessageDialog, response: str, names: List[str]
    ) -> None:
        if response != "delete":
            return
        try:
            res = self.backend.delete_trash(names)
            self._show_toast(
                self.tr.t(
                    "trash_deleted_toast",
                    count=res.get("processed", 0),
                    size=format_bytes(int(res.get("freed_bytes", 0))),
                )
            )
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))
        self._refresh_trash_async()

    def _on_trash_empty_clicked(self, _btn: Gtk.Button) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=self.tr.t("trash_confirm_empty_title"),
            body=self.tr.t(
                "trash_confirm_empty_body",
                size=format_bytes(self.trash_report.total_bytes),
            ),
        )
        dialog.add_response("cancel", self.tr.t("confirm_cancel"))
        dialog.add_response("empty", self.tr.t("trash_btn_empty"))
        dialog.set_response_appearance("empty", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", self._on_trash_empty_confirmed)
        dialog.present()

    def _on_trash_empty_confirmed(self, _dlg: Adw.MessageDialog, response: str) -> None:
        if response != "empty":
            return
        try:
            res = self.backend.empty_trash()
            self._show_toast(
                self.tr.t(
                    "trash_deleted_toast",
                    count=res.get("processed", 0),
                    size=format_bytes(int(res.get("freed_bytes", 0))),
                )
            )
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))
        self._refresh_trash_async()

    def _on_open_folder(self, _btn: Gtk.Button, folder_path: str) -> None:
        if folder_path and os.path.isdir(folder_path):
            subprocess.Popen(
                ["xdg-open", folder_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _on_trash_large_file(
        self, _btn: Gtk.Button, item: LargeFileItem, row: Adw.ActionRow
    ) -> None:
        try:
            freed = self.backend.trash_file(item.path)
        except Exception as exc:
            self._show_toast(self.tr.t("toast_error", err=str(exc)))
            return

        if self.lf_report and item in self.lf_report.files:
            self.lf_report.files.remove(item)
        if row in self.lf_file_rows:
            self.lf_files_group.remove(row)
            self.lf_file_rows.remove(row)
        self._show_toast(
            self.tr.t("toast_file_trashed", name=item.name, size=format_bytes(freed))
        )

    # ==================== Disk Health (S.M.A.R.T.) ====================

    def _refresh_disks_async(self) -> None:
        def worker() -> None:
            try:
                disks, smartctl_ok = self.backend.list_physical_disks()
                GLib.idle_add(self._on_disks_loaded, disks, smartctl_ok, None)
            except Exception as exc:
                GLib.idle_add(self._on_disks_loaded, [], False, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_disks_loaded(
        self, disks: List[PhysicalDisk], smartctl_ok: bool, error: Optional[str]
    ) -> bool:
        if error:
            self._show_toast(self.tr.t("toast_error", err=error))
            return False
        self.disks = disks
        self.smartctl_installed = smartctl_ok
        self.dh_missing_banner.set_visible(not smartctl_ok)
        self._render_disks_list()
        return False

    def _render_disks_list(self) -> None:
        self._clear_group_rows(self.dh_disks_group, self.disk_rows)

        if not self.disks:
            row = Adw.ActionRow()
            row.set_title(self.tr.t("dh_no_disks"))
            self.dh_disks_group.add(row)
            self.disk_rows.append(row)
            return

        for disk in self.disks:
            row = Adw.ActionRow()
            media = "HDD" if disk.rotational else ("NVMe" if disk.name.startswith("nvme") else "SSD")
            row.set_title(f"{disk.model}  ({disk.device_path})")

            health = self.disk_health_cache.get(disk.device_path)
            subtitle_parts = [f"{format_bytes(disk.size_bytes)} • {media} • {disk.transport}"]

            if health is not None:
                prev = self.disk_prev_snapshot.get(disk.device_path)
                hist_len = len(self.state_store.get_smart_history(disk.device_path))

                def fmt_delta(cur: Optional[int], key: str, suffix_str: str = "") -> str:
                    if cur is None or not prev or prev.get(key) is None:
                        return ""
                    diff = cur - int(prev[key])
                    if diff == 0:
                        return ""
                    sign = "+" if diff > 0 else ""
                    return f" ({sign}{diff}{suffix_str})"

                if health.smart_unsupported:
                    subtitle_parts.append(self.tr.t("dh_unsupported_msg"))
                elif health.ok:
                    metrics: List[str] = []
                    if health.temperature_c is not None:
                        metrics.append(
                            self.tr.t("dh_metric_temp", val=health.temperature_c)
                            + fmt_delta(health.temperature_c, "temperature_c", " °C")
                        )
                    if health.power_on_hours is not None:
                        metrics.append(self.tr.t("dh_metric_hours", val=health.power_on_hours))
                    if health.nvme_remaining_life_pct is not None:
                        metrics.append(
                            self.tr.t("dh_metric_nvme_life", val=health.nvme_remaining_life_pct)
                            + fmt_delta(health.nvme_remaining_life_pct, "nvme_remaining_life_pct", "%")
                        )
                    if health.nvme_available_spare_pct is not None:
                        metrics.append(
                            self.tr.t("dh_metric_nvme_spare", val=health.nvme_available_spare_pct)
                        )
                    if health.sata_reallocated_sectors is not None:
                        metrics.append(
                            self.tr.t("dh_metric_sata_realloc", val=health.sata_reallocated_sectors)
                            + fmt_delta(
                                health.sata_reallocated_sectors, "sata_reallocated_sectors"
                            )
                        )
                    if health.sata_pending_sectors is not None:
                        metrics.append(
                            self.tr.t("dh_metric_sata_pending", val=health.sata_pending_sectors)
                            + fmt_delta(health.sata_pending_sectors, "sata_pending_sectors")
                        )
                    if hist_len > 0:
                        metrics.append(self.tr.t("dh_history_count", count=hist_len))
                    if metrics:
                        subtitle_parts.append(" • ".join(metrics))
                elif health.error:
                    subtitle_parts.append(health.error)

            row.set_subtitle("\n".join(subtitle_parts))

            suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            suffix.set_valign(Gtk.Align.CENTER)

            if health is not None:
                badge = Gtk.Label(label=self.tr.t(f"dh_status_{health.status}"))
                badge.add_css_class("badge-pill")
                if health.status == "healthy":
                    badge.add_css_class("badge-safe")
                elif health.status == "caution":
                    badge.add_css_class("badge-caution")
                elif health.status == "critical":
                    badge.add_css_class("badge-critical")
                else:
                    badge.add_css_class("badge-kind")
                suffix.append(badge)

            inspect_btn = Gtk.Button(label=self.tr.t("dh_btn_inspect"))
            inspect_btn.add_css_class("pill")
            inspect_btn.set_sensitive(disk.supported_for_smart and self.smartctl_installed)
            inspect_btn.connect("clicked", self._on_inspect_disk_clicked, disk.device_path)
            suffix.append(inspect_btn)

            row.add_suffix(suffix)
            self.dh_disks_group.add(row)
            self.disk_rows.append(row)

    def _on_inspect_disk_clicked(self, btn: Gtk.Button, device_path: str) -> None:
        if self.disk_inspect_busy:
            return
        self.disk_inspect_busy = True
        btn.set_sensitive(False)
        btn.set_label(self.tr.t("dh_inspecting"))

        def worker() -> None:
            try:
                result = self.backend.inspect_disk_health(device_path)
            except Exception as exc:
                result = DiskHealthResult(device=device_path, ok=False, error=str(exc))
            GLib.idle_add(self._on_disk_health_ready, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_disk_health_ready(self, result: DiskHealthResult) -> bool:
        self.disk_inspect_busy = False
        if result.auth_cancelled:
            self._show_toast(self.tr.t("toast_auth_cancelled"))
            self._render_disks_list()
            return False

        if result.smartctl_missing:
            self.smartctl_installed = False
            self.dh_missing_banner.set_visible(True)

        if result.ok and not result.smart_unsupported:
            prev = self.state_store.record_smart_snapshot(result)
            self.disk_prev_snapshot[result.device] = prev
        self.disk_health_cache[result.device] = result
        self._render_disks_list()
        return False

    # ==================== About & Safe SHA-256 Updater ====================

    def _on_check_updates_clicked(self, _button: Gtk.Button) -> None:
        if self.update_check_busy or self.update_install_busy:
            return
        self.update_check_busy = True
        self.btn_check_updates.set_sensitive(False)
        self.btn_check_updates.set_label(self.tr.t("about_checking"))
        self.btn_install_update.set_visible(False)
        self.btn_open_deb_dir.set_visible(False)

        def worker() -> None:
            try:
                res = check_latest_release(__version__, timeout=8)
                GLib.idle_add(self._on_update_check_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_update_check_done, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_check_done(
        self, res: Optional[UpdateCheckResult], error: Optional[str]
    ) -> bool:
        self.update_check_busy = False
        self.btn_check_updates.set_sensitive(True)
        self.btn_check_updates.set_label(self.tr.t("about_btn_check"))

        if error:
            self._show_toast(self.tr.t("toast_error", err=error))
            return False

        assert res is not None
        self.latest_release = res
        if res.body:
            self.release_notes_label.set_label(res.body)

        self.upd_status_row.set_visible(True)
        self.upd_status_badge.remove_css_class("badge-safe")
        self.upd_status_badge.remove_css_class("badge-admin")

        if res.update_available:
            self.upd_status_badge.set_label(
                self.tr.t("about_new_available", ver=res.latest_version)
            )
            self.upd_status_badge.add_css_class("badge-admin")
            self.btn_install_update.set_visible(True)
        else:
            self.upd_status_badge.set_label(
                self.tr.t("about_up_to_date", ver=res.current_version)
            )
            self.upd_status_badge.add_css_class("badge-safe")
            self.btn_install_update.set_visible(False)
        return False

    def _on_install_update_clicked(self, _button: Gtk.Button) -> None:
        if self.latest_release is None or self.update_install_busy or self.update_check_busy:
            return
        self.update_install_busy = True
        release = self.latest_release
        self.btn_install_update.set_sensitive(False)
        self.btn_install_update.set_label(self.tr.t("about_updating"))
        self.btn_check_updates.set_sensitive(False)

        def worker() -> None:
            try:
                deb_path, distro_tag, sha256_hex = download_and_verify_deb(release)
                ok, reason = install_verified_deb(
                    deb_path,
                    version=release.latest_version,
                    distro_tag=distro_tag,
                    sha256_hex=sha256_hex,
                )
                GLib.idle_add(
                    self._on_update_install_done,
                    release.latest_version,
                    deb_path,
                    ok,
                    reason,
                    None,
                )
            except Exception as exc:
                GLib.idle_add(
                    self._on_update_install_done,
                    release.latest_version,
                    None,
                    False,
                    "",
                    str(exc),
                )

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_install_done(
        self,
        latest_ver: str,
        deb_path: Optional[Path],
        ok: bool,
        reason: str,
        error: Optional[str],
    ) -> bool:
        self.update_install_busy = False
        self.btn_install_update.set_sensitive(True)
        self.btn_install_update.set_label(self.tr.t("about_btn_update"))
        self.btn_check_updates.set_sensitive(True)

        if error:
            self._show_toast(self.tr.t("toast_error", err=error))
            return False

        if ok:
            self.btn_install_update.set_visible(False)
            self._show_toast(self.tr.t("about_update_success", ver=latest_ver))
        else:
            if deb_path is not None:
                self.downloaded_deb_dir = str(deb_path.parent)
                self.btn_open_deb_dir.set_visible(True)
                self._show_toast(
                    self.tr.t("about_update_manual", path=str(deb_path), reason=reason)
                )
            else:
                self._show_toast(self.tr.t("toast_error", err=reason))
        return False

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast(title=message)
        self.toast_overlay.add_toast(toast)

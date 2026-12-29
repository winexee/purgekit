"""Main PurgeKit GTK 4 / Libadwaita window (compatible with GTK 4.8.3 / Libadwaita 1.2.2)."""

import os
import subprocess
import threading
from pathlib import Path
from typing import Dict, List, Optional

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
    LargeFileItem,
    LargeFilesReport,
    format_bytes,
)

GITHUB_URL = "https://github.com/winexee/purgekit"
THRESHOLD_MB_OPTIONS = [50, 100, 250, 500]

APP_CSS = """
.summary-card {
    padding: 18px 20px;
    border-radius: 14px;
}

.hero-size {
    font-size: 24px;
    font-weight: 800;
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

.size-label {
    font-weight: 600;
    min-width: 110px;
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
        self.tr = Translator("tr")
        self.is_dark = False
        self.busy = False
        self.lf_busy = False
        self.has_scanned = False
        self.delete_mode = "trash"  # "trash" (default safe) | "permanent"

        self.items: Dict[str, CleanerItemState] = {}
        self.row_widgets: Dict[str, ItemRowWidgets] = {}
        self.category_groups: Dict[str, Adw.PreferencesGroup] = {}

        self.lf_report: Optional[LargeFilesReport] = None
        self.lf_dir_rows: List[Gtk.Widget] = []
        self.lf_file_rows: List[Gtk.Widget] = []

        self.set_default_size(900, 760)
        self.set_size_request(660, 540)

        self._install_css()
        self._build_ui()
        self._load_catalog()
        self._apply_translations()

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        # Compatible with GTK 4.8.3 (Debian 12 / Pardus 23) and GTK 4.12+ (Ubuntu 24.04 / Debian 13)
        if hasattr(provider, "load_from_string"):
            provider.load_from_string(APP_CSS)
        else:
            provider.load_from_data(APP_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _build_ui(self) -> None:
        # Compatible with GTK 4.8.3 / Libadwaita 1.2.2
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.toast_overlay.set_child(root_box)

        # ViewStack (Cleaner + Large Files)
        self.view_stack = Adw.ViewStack()
        self.view_stack.set_vexpand(True)

        # HeaderBar with ViewSwitcher
        header = Adw.HeaderBar()
        self.view_switcher = Adw.ViewSwitcher()
        self.view_switcher.set_stack(self.view_stack)
        self.view_switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self.view_switcher)

        self.about_button = Gtk.Button(icon_name="help-about-symbolic")
        self.about_button.connect("clicked", self._on_about_clicked)
        header.pack_end(self.about_button)

        self.lang_button = Gtk.Button(label="TR")
        self.lang_button.connect("clicked", self._on_toggle_language)
        header.pack_end(self.lang_button)

        self.theme_button = Gtk.Button(icon_name="weather-clear-night-symbolic")
        self.theme_button.connect("clicked", self._on_toggle_theme)
        header.pack_end(self.theme_button)

        root_box.append(header)
        root_box.append(self.view_stack)

        # Build Tab 1: Cleaner (add_titled + set_icon_name works across Libadwaita 1.0 - 1.9)
        cleaner_page = self._build_cleaner_tab()
        self.cleaner_stack_page = self.view_stack.add_titled(
            cleaner_page, "cleaner", "Temizleyici"
        )
        self.cleaner_stack_page.set_icon_name("edit-clear-all-symbolic")

        # Build Tab 2: Large Files
        lf_page = self._build_large_files_tab()
        self.lf_stack_page = self.view_stack.add_titled(
            lf_page, "large_files", "Büyük Dosyalar"
        )
        self.lf_stack_page.set_icon_name("drive-harddisk-symbolic")

    def _build_cleaner_tab(self) -> Gtk.Widget:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(860)
        clamp.set_margin_top(16)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(16)
        clamp.set_margin_end(16)
        scrolled.set_child(clamp)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        clamp.set_child(self.content_box)

        # --- Top Wise-style Summary Card ---
        summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        summary_card.add_css_class("card")
        summary_card.add_css_class("summary-card")
        self.content_box.append(summary_card)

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

        # Delete mode selector + quick selection shortcuts
        controls_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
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

        # --- Running App Warning Banner ---
        self.warning_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.warning_banner.add_css_class("warning-banner")
        self.warning_banner.set_visible(False)
        warn_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        self.warning_banner.append(warn_icon)
        self.warning_label = Gtk.Label(label="")
        self.warning_label.set_xalign(0.0)
        self.warning_label.set_wrap(True)
        self.warning_banner.append(self.warning_label)
        self.content_box.append(self.warning_banner)

        # --- Category Groups ---
        for cat_key in ("common", "system", "developer"):
            group = Adw.PreferencesGroup()
            self.category_groups[cat_key] = group
            self.content_box.append(group)

        return scrolled

    def _build_large_files_tab(self) -> Gtk.Widget:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(860)
        clamp.set_margin_top(16)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(16)
        clamp.set_margin_end(16)
        scrolled.set_child(clamp)

        lf_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        clamp.set_child(lf_box)

        # Top control card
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
        self.lf_threshold_dropdown.set_selected(1)  # Default: 100 MB+
        lf_top.append(self.lf_threshold_dropdown)

        self.lf_scan_button = Gtk.Button(label="Tara")
        self.lf_scan_button.add_css_class("suggested-action")
        self.lf_scan_button.add_css_class("pill")
        self.lf_scan_button.connect("clicked", self._on_lf_scan_clicked)
        lf_top.append(self.lf_scan_button)

        self.lf_progress = Gtk.ProgressBar()
        self.lf_progress.set_fraction(0.0)
        lf_card.append(self.lf_progress)

        # Top Directories Group
        self.lf_dirs_group = Adw.PreferencesGroup()
        self.lf_dirs_group.set_visible(False)
        lf_box.append(self.lf_dirs_group)

        # Large Files Group
        self.lf_files_group = Adw.PreferencesGroup()
        self.lf_files_group.set_visible(False)
        lf_box.append(self.lf_files_group)

        return scrolled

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
                lock_icon = Gtk.Image.new_from_icon_name("changes-prevent-symbolic")
                suffix_box.append(lock_icon)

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

    def _apply_translations(self) -> None:
        self.set_title(self.tr.t("app_title"))
        self.cleaner_stack_page.set_title(self.tr.t("tab_cleaner"))
        self.lf_stack_page.set_title(self.tr.t("tab_large_files"))

        self.lang_button.set_label(self.tr.lang.upper())
        self.lang_button.set_tooltip_text(self.tr.t("btn_lang_tooltip"))
        self.theme_button.set_tooltip_text(self.tr.t("btn_theme_tooltip"))
        self.about_button.set_tooltip_text(self.tr.t("btn_about_tooltip"))

        self.scan_button.set_label(
            self.tr.t("btn_scanning") if self.busy else self.tr.t("btn_scan")
        )
        self.clean_button.set_label(
            self.tr.t("btn_cleaning") if self.busy else self.tr.t("btn_clean")
        )
        self.delete_mode_label.set_label(self.tr.t("delete_mode_label"))
        self.mode_trash_btn.set_label(self.tr.t("mode_trash"))
        self.mode_perm_btn.set_label(self.tr.t("mode_permanent"))
        self.btn_select_recommended.set_label(self.tr.t("btn_select_recommended"))
        self.btn_select_all.set_label(self.tr.t("btn_select_all"))
        self.btn_select_none.set_label(self.tr.t("btn_select_none"))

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

        # Large Files Tab translations
        self.lf_threshold_label.set_label(self.tr.t("lf_threshold_label"))
        self.lf_scan_button.set_label(
            self.tr.t("btn_scanning") if self.lf_busy else self.tr.t("btn_scan")
        )
        self.lf_dirs_group.set_title(self.tr.t("lf_top_dirs_title"))
        self.lf_dirs_group.set_description(self.tr.t("lf_top_dirs_desc"))
        self.lf_files_group.set_title(self.tr.t("lf_files_title"))
        self.lf_files_group.set_description(self.tr.t("lf_files_desc"))

        if self.lf_report is None and not self.lf_busy:
            self.lf_status_label.set_label(self.tr.t("lf_idle"))
        elif self.lf_report is not None and not self.lf_busy:
            self._render_large_files_report()

        self._refresh_summary()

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

        if not self.has_scanned:
            self.hero_label.set_label("0 B")
            self.status_label.set_label(self.tr.t("summary_idle"))
            self.clean_button.set_sensitive(False)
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
            self.clean_button.set_sensitive(True)
        else:
            self.status_label.set_label(self.tr.t("summary_nothing"))
            self.clean_button.set_sensitive(False)

    # ==================== Header & Quick Actions ====================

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

    def _on_about_clicked(self, _button: Gtk.Button) -> None:
        # Adw.AboutWindow is available since Libadwaita 1.2
        about = Adw.AboutWindow(
            transient_for=self,
            application_name="PurgeKit",
            application_icon="tr.purgekit.PurgeKit",
            version=__version__,
            developer_name="PurgeKit Contributors",
            website=GITHUB_URL,
            issue_url=f"{GITHUB_URL}/issues",
            license_type=Gtk.License.GPL_3_0,
            comments=self.tr.t("about_comments"),
        )
        about.present()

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

    # ==================== Cleaner Scan & Clean Flow ====================

    def _set_busy(self, busy: bool, status_key: Optional[str] = None) -> None:
        self.busy = busy
        self.scan_button.set_sensitive(not busy)
        self.clean_button.set_sensitive(False if busy else self.has_scanned)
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
                GLib.idle_add(self._on_clean_complete, summary, fresh_scan, None)
            except Exception as exc:
                GLib.idle_add(self._on_clean_complete, None, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_clean_complete(
        self,
        summary: Optional[CleanSummary],
        fresh_scan: Optional[Dict[str, dict]],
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

        self._set_busy(False)

        if summary:
            self._show_result_summary_dialog(summary)

        return False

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

    # ==================== Large Files Analyzer Tab ====================

    def _on_lf_scan_clicked(self, _button: Gtk.Button) -> None:
        if self.lf_busy:
            return
        idx = self.lf_threshold_dropdown.get_selected()
        min_mb = THRESHOLD_MB_OPTIONS[idx] if 0 <= idx < len(THRESHOLD_MB_OPTIONS) else 100

        self.lf_busy = True
        self.lf_scan_button.set_sensitive(False)
        self.lf_scan_button.set_label(self.tr.t("btn_scanning"))
        self.lf_status_label.set_label(self.tr.t("lf_scanning"))
        self.lf_progress.pulse()
        GLib.timeout_add(120, self._pulse_lf_progress)

        def worker() -> None:
            try:
                report = self.backend.scan_large_files(min_mb=min_mb)
                GLib.idle_add(self._on_lf_scan_complete, report, None)
            except Exception as exc:
                GLib.idle_add(self._on_lf_scan_complete, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _pulse_lf_progress(self) -> bool:
        if not self.lf_busy:
            return False
        self.lf_progress.pulse()
        return True

    def _on_lf_scan_complete(
        self, report: Optional[LargeFilesReport], error: Optional[str]
    ) -> bool:
        self.lf_busy = False
        self.lf_scan_button.set_sensitive(True)
        self.lf_scan_button.set_label(self.tr.t("btn_scan"))
        self.lf_progress.set_fraction(1.0)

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
                    symlinks=report.skipped_symlinks,
                )
            )
        else:
            self.lf_status_label.set_label(self.tr.t("lf_empty"))

        # Render Top Directories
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

        # Render Large Files
        self.lf_files_group.set_visible(bool(report.files))
        for f in report.files:
            row = Adw.ActionRow()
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

    def _on_open_folder(self, _btn: Gtk.Button, folder_path: str) -> None:
        if os.path.isdir(folder_path):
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
            self.tr.t(
                "toast_file_trashed",
                name=item.name,
                size=format_bytes(freed),
            )
        )

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast(title=message)
        self.toast_overlay.add_toast(toast)

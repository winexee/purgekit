"""Main ClearBox GTK 4 / Libadwaita window (compatible with GTK 4.8.3 / Libadwaita 1.2.2)."""

import threading
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from .backend import ClearBoxBackend
from .i18n import Translator
from .models import CleanSummary, CleanerItemState, format_bytes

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


class ClearBoxWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, backend: ClearBoxBackend) -> None:
        super().__init__(application=app)
        self.backend = backend
        self.tr = Translator("tr")
        self.is_dark = False
        self.busy = False
        self.has_scanned = False

        self.items: Dict[str, CleanerItemState] = {}
        self.row_widgets: Dict[str, ItemRowWidgets] = {}
        self.category_groups: Dict[str, Adw.PreferencesGroup] = {}

        self.set_default_size(840, 720)
        self.set_size_request(620, 520)

        self._install_css()
        self._build_ui()
        self._load_catalog()
        self._apply_translations()

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(APP_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _build_ui(self) -> None:
        # Compatible with Libadwaita 1.2.2 (no Adw.ToolbarView required)
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.toast_overlay.set_child(root_box)

        # HeaderBar
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title="ClearBox", subtitle="")
        header.set_title_widget(self.title_widget)

        self.lang_button = Gtk.Button(label="TR")
        self.lang_button.connect("clicked", self._on_toggle_language)
        header.pack_end(self.lang_button)

        self.theme_button = Gtk.Button(icon_name="weather-clear-night-symbolic")
        self.theme_button.connect("clicked", self._on_toggle_theme)
        header.pack_end(self.theme_button)

        root_box.append(header)

        # Scrollable main area
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root_box.append(scrolled)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(820)
        clamp.set_margin_top(16)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(16)
        clamp.set_margin_end(16)
        scrolled.set_child(clamp)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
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

        # --- Running App Warning Banner (hidden by default) ---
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
        self.title_widget.set_title(self.tr.t("app_title"))
        self.title_widget.set_subtitle(self.tr.t("app_subtitle"))

        self.lang_button.set_label(self.tr.lang.upper())
        self.lang_button.set_tooltip_text(self.tr.t("btn_lang_tooltip"))
        self.theme_button.set_tooltip_text(self.tr.t("btn_theme_tooltip"))

        self.scan_button.set_label(
            self.tr.t("btn_scanning") if self.busy else self.tr.t("btn_scan")
        )
        self.clean_button.set_label(
            self.tr.t("btn_cleaning") if self.busy else self.tr.t("btn_clean")
        )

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

    def _on_item_toggled(self, check: Gtk.CheckButton, item_id: str) -> None:
        if item_id in self.items:
            self.items[item_id].selected = check.get_active()
            self._refresh_summary()

    def _set_busy(self, busy: bool, status_key: Optional[str] = None) -> None:
        self.busy = busy
        self.scan_button.set_sensitive(not busy)
        self.clean_button.set_sensitive(False if busy else self.has_scanned)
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

        if admin_items:
            body = self.tr.t(
                "confirm_body_with_admin",
                count=len(selected),
                admin_count=len(admin_items),
                size=format_bytes(total_bytes),
            )
        else:
            body = self.tr.t(
                "confirm_body_user_only",
                count=len(selected),
                size=format_bytes(total_bytes),
            )

        # Adw.MessageDialog is available since Libadwaita 1.2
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

        self._set_busy(True, "summary_cleaning")

        def worker() -> None:
            try:
                summary = self.backend.clean_selected(user_ids, admin_ids)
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
            self._show_toast(
                self.tr.t(
                    "summary_cleaned",
                    size=format_bytes(summary.freed_bytes),
                    files=summary.deleted_files,
                )
            )
            if summary.auth_cancelled:
                self._show_toast(self.tr.t("toast_auth_cancelled"))
            if summary.skipped_running:
                self._show_toast(
                    self.tr.t(
                        "toast_skipped_running",
                        apps=", ".join(summary.skipped_running),
                    )
                )
            if summary.errors:
                self._show_toast(self.tr.t("toast_error", err=summary.errors[0]))

        return False

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast(title=message)
        self.toast_overlay.add_toast(toast)

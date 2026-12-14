"""Mobile-first GTK4 + Libadwaita UI for PineDoctor diagnostics, warnings, and fixes."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME
from .checks import (
    DiagnosticItem,
    SystemDiagnostics,
    TelemetrySnapshot,
    compute_health_score,
    export_report_markdown,
)
from .sudo_manager import SudoSession

CATEGORY_FILTERS = [
    ("all", "All"),
    ("battery", "Battery"),
    ("kernel", "Kernel"),
    ("modem", "Modem"),
    ("thermal", "Thermal"),
    ("memory", "Memory"),
    ("storage", "Storage"),
    ("services", "Services"),
]


class PineDoctorWindow(Adw.ApplicationWindow):
    """Responsive 360px PinePhone Pro diagnostics and optimization window."""

    def __init__(self, app: Adw.Application, diag: Optional[SystemDiagnostics] = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.diag = diag or SystemDiagnostics()
        self.sudo = SudoSession()

        self._telemetry: Optional[TelemetrySnapshot] = None
        self._items: List[DiagnosticItem] = []
        self._category_filter = "all"
        self._scan_busy = False
        self._fix_busy = False
        self._cleaned_up = False
        self._telem_timer_id: Optional[int] = None
        self._filter_btns: Dict[str, Gtk.ToggleButton] = {}
        self._suppress_filter = False
        self._suppress_sleep_toggle = False
        self._log_lines: List[str] = []

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pinedoctor-window")

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)
        self._refresh_root_button()

        if self.props.is_active:
            self._telem_timer_id = GLib.timeout_add_seconds(5, self._on_telemetry_tick)
        self.run_scan_async()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toast_overlay.set_child(tv)
        self.set_content(self.toast_overlay)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="System Diagnostics & Tuning"))

        self.scan_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Rescan System")
        self.scan_btn.connect("clicked", lambda *_: self.run_scan_async())
        header.pack_start(self.scan_btn)

        export_btn = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Export Markdown Report")
        export_btn.connect("clicked", lambda *_: self._on_export_report())
        header.pack_end(export_btn)

        self.root_btn = Gtk.Button(tooltip_text="Unlock or Lock Root (sudo) Fixes")
        rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.root_icon = Gtk.Image.new_from_icon_name("channel-insecure-symbolic")
        self.root_lbl = Gtk.Label(label="Root")
        rbox.append(self.root_icon)
        rbox.append(self.root_lbl)
        self.root_btn.set_child(rbox)
        self.root_btn.connect("clicked", lambda *_: self.open_root_dialog())
        header.pack_end(self.root_btn)

        tv.add_top_bar(header)

        self.view_stack = Adw.ViewStack()
        tv.set_content(self.view_stack)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        tv.add_bottom_bar(self.switcher_bar)

        self._build_overview_tab()
        self._build_diagnostics_tab()
        self._build_optimize_tab()

    def _build_overview_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10, margin_bottom=10, margin_start=10, margin_end=10)

        # Health Score Hero Card
        score_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        score_card.add_css_class("score-card")

        score_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.score_lbl = Gtk.Label(label="--", xalign=0)
        self.score_lbl.add_css_class("score-good")
        score_sub = Gtk.Label(label="HEALTH SCORE", xalign=0)
        score_sub.add_css_class("metric-title")
        score_col.append(self.score_lbl)
        score_col.append(score_sub)

        summary_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        self.overview_headline = Gtk.Label(label="Scanning hardware & services…", xalign=0, wrap=True)
        self.overview_headline.add_css_class("heading")
        self.overview_counts = Gtk.Label(label="", xalign=0, wrap=True)
        self.overview_counts.add_css_class("dim-label")
        self.overview_kernel = Gtk.Label(label="", xalign=0, wrap=True)
        self.overview_kernel.add_css_class("dim-label")
        summary_col.append(self.overview_headline)
        summary_col.append(self.overview_counts)
        summary_col.append(self.overview_kernel)

        self.scan_spinner = Gtk.Spinner()
        score_card.append(score_col)
        score_card.append(summary_col)
        score_card.append(self.scan_spinner)
        outer.append(score_card)

        # 2x2 Telemetry Cards Grid
        grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True)
        self._telem_labels: Dict[str, Gtk.Label] = {}
        cards = [
            ("battery", "BATTERY", 0, 0),
            ("modem", "4G MODEM", 1, 0),
            ("thermal", "THERMALS & LOAD", 0, 1),
            ("memory", "RAM & ZRAM", 1, 1),
        ]
        for key, heading, col, row in cards:
            cbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            cbox.add_css_class("metric-card")
            hlbl = Gtk.Label(label=heading, xalign=0)
            hlbl.add_css_class("metric-title")
            vlbl = Gtk.Label(label="—", xalign=0, wrap=True)
            vlbl.add_css_class("metric-value")
            self._telem_labels[key] = vlbl
            cbox.append(hlbl)
            cbox.append(vlbl)
            grid.attach(cbox, col, row, 1, 1)
        outer.append(grid)

        # Action Priority Section ("Needs Attention")
        att_lbl = Gtk.Label(label="Priority Warnings & Available Fixes", xalign=0)
        att_lbl.add_css_class("heading")
        outer.append(att_lbl)

        self.priority_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr_in = Gtk.ScrolledWindow(vexpand=True)
        scr_in.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr_in.set_child(self.priority_list)
        outer.append(scr_in)

        self.view_stack.add_titled_with_icon(outer, "overview", "Overview", "speedometer-symbolic")

    def _build_diagnostics_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)

        fscroll = Gtk.ScrolledWindow()
        fscroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        fscroll.set_propagate_natural_height(True)
        fbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        for key, title in CATEGORY_FILTERS:
            btn = Gtk.ToggleButton(label=title, active=(key == "all"))
            btn.add_css_class("filter-chip")
            btn.connect("toggled", self._on_filter_toggled, key)
            self._filter_btns[key] = btn
            fbox.append(btn)
        fscroll.set_child(fbox)
        outer.append(fscroll)

        self.diag_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.diag_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "diagnostics", "Diagnostics", "dialog-information-symbolic")

    def _build_optimize_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10, margin_bottom=10, margin_start=10, margin_end=10)

        # Sleep Mode Switcher (Deep vs s2idle)
        sleep_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sleep_card.add_css_class("diag-card")
        sleep_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sleep_title = Gtk.Label(label="System Sleep Mode", xalign=0, hexpand=True)
        sleep_title.add_css_class("heading")
        self.sleep_mode_badge = Gtk.Label(label="--")
        self.sleep_mode_badge.add_css_class("pill-status")
        self.sleep_mode_badge.add_css_class("pill-info")
        sleep_hdr.append(sleep_title)
        sleep_hdr.append(self.sleep_mode_badge)
        sleep_card.append(sleep_hdr)

        self.sleep_mode_desc = Gtk.Label(
            label="Deep saves battery (with Wi-Fi teardown hook); s2idle avoids RK3399 deep-sleep hangs.",
            xalign=0,
            wrap=True,
        )
        self.sleep_mode_desc.add_css_class("dim-label")
        sleep_card.append(self.sleep_mode_desc)

        sleep_toggle_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        sleep_toggle_row.add_css_class("linked")
        self.sleep_deep_btn = Gtk.ToggleButton(label="Deep (Battery)")
        self.sleep_s2idle_btn = Gtk.ToggleButton(label="s2idle (Reliable)")
        self.sleep_deep_btn.connect("toggled", self._on_sleep_mode_toggled, "deep")
        self.sleep_s2idle_btn.connect("toggled", self._on_sleep_mode_toggled, "s2idle")
        sleep_toggle_row.append(self.sleep_deep_btn)
        sleep_toggle_row.append(self.sleep_s2idle_btn)
        sleep_card.append(sleep_toggle_row)
        outer.append(sleep_card)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        self.apply_user_btn = Gtk.Button(label="Apply User Fixes")
        self.apply_user_btn.add_css_class("suggested-action")
        self.apply_user_btn.add_css_class("opt-pill")
        self.apply_user_btn.connect("clicked", lambda *_: self._apply_batch_fixes(requires_root=False))

        self.apply_root_btn = Gtk.Button(label="Apply Root Fixes")
        self.apply_root_btn.add_css_class("opt-pill")
        self.apply_root_btn.connect("clicked", lambda *_: self._apply_batch_fixes(requires_root=True))

        btn_row.append(self.apply_user_btn)
        btn_row.append(self.apply_root_btn)
        outer.append(btn_row)

        opt_hdr = Gtk.Label(label="Available Optimizations & System Fixes", xalign=0)
        opt_hdr.add_css_class("heading")
        outer.append(opt_hdr)

        self.opt_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        opt_scr = Gtk.ScrolledWindow(vexpand=True)
        opt_scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        opt_scr.set_child(self.opt_list)
        outer.append(opt_scr)

        log_hdr = Gtk.Label(label="Action & Fix Output Log", xalign=0)
        log_hdr.add_css_class("heading")
        outer.append(log_hdr)

        self.log_label = Gtk.Label(label="No fixes executed yet.", xalign=0, yalign=0, wrap=True)
        self.log_label.add_css_class("cmd-box")
        log_scr = Gtk.ScrolledWindow()
        log_scr.set_min_content_height(90)
        log_scr.set_max_content_height(130)
        log_scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        log_scr.set_child(self.log_label)
        outer.append(log_scr)

        self.view_stack.add_titled_with_icon(outer, "optimize", "Optimize", "emblem-system-symbolic")
        self._refresh_sleep_mode_ui()

    # ------------------------------------------------------------------
    # State & Scanning
    # ------------------------------------------------------------------
    def _refresh_root_button(self) -> None:
        self.root_btn.remove_css_class("sudo-pill-locked")
        self.root_btn.remove_css_class("sudo-pill-unlocked")
        if self.sudo.is_unlocked:
            self.root_btn.add_css_class("sudo-pill-unlocked")
            self.root_icon.set_from_icon_name("channel-secure-symbolic")
            self.root_lbl.set_text("sudo ON")
        else:
            self.root_btn.add_css_class("sudo-pill-locked")
            self.root_icon.set_from_icon_name("channel-insecure-symbolic")
            self.root_lbl.set_text("Root")

    def _on_filter_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if self._suppress_filter:
            return
        if not btn.get_active():
            if self._category_filter == key:
                self._suppress_filter = True
                btn.set_active(True)
                self._suppress_filter = False
            return
        self._suppress_filter = True
        for k, b in self._filter_btns.items():
            b.set_active(k == key)
        self._suppress_filter = False
        self._category_filter = key
        self._render_diagnostic_lists()

    def _on_active_changed(self, *_args) -> None:
        if self._cleaned_up:
            return
        if self.props.is_active:
            if self._telem_timer_id is None:
                self._telem_timer_id = GLib.timeout_add_seconds(5, self._on_telemetry_tick)
        elif self._telem_timer_id is not None:
            try:
                GLib.source_remove(self._telem_timer_id)
            except Exception:
                pass
            self._telem_timer_id = None

    def _on_telemetry_tick(self) -> bool:
        if self._cleaned_up:
            self._telem_timer_id = None
            return False
        if not self.props.is_active or self._scan_busy:
            return True

        def work() -> None:
            try:
                snap = self.diag.collect_telemetry()
                GLib.idle_add(self._apply_telemetry_ui, snap)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        return True

    def _apply_telemetry_ui(self, snap: TelemetrySnapshot) -> bool:
        if self._cleaned_up:
            return False
        self._telemetry = snap
        self._telem_labels["battery"].set_text(
            f"{snap.battery_pct}% {snap.battery_status}\n{snap.battery_voltage_mv} mV · {snap.battery_current_ma:+d} mA\nWear {snap.battery_wear_pct:.0f}% · {snap.battery_temp_c:.1f}°C"
        )
        self._telem_labels["modem"].set_text(
            f"{snap.modem_state}\n{snap.modem_tech} · {snap.modem_signal}% ({snap.modem_operator})\nUSB power={snap.modem_usb_control}"
        )
        self._telem_labels["thermal"].set_text(
            f"CPU {snap.cpu_temp_c:.1f}°C · GPU {snap.gpu_temp_c:.1f}°C\nLoad {snap.load_1m:.2f} · Up {snap.uptime_str}"
        )
        self._telem_labels["memory"].set_text(
            f"RAM {snap.mem_used_mb}/{snap.mem_total_mb} MiB\nSwap {snap.swap_used_mb}/{snap.swap_total_mb} MiB\nDisk {snap.root_used_pct}% ({snap.root_avail_gb:.1f}G free)"
        )
        self.overview_kernel.set_text(f"Kernel: {snap.kernel_release} · {snap.timestamp}")
        return False

    def run_scan_async(self) -> None:
        if self._scan_busy or self._cleaned_up:
            return
        self._scan_busy = True
        self.scan_btn.set_sensitive(False)
        self.scan_spinner.start()

        def work() -> None:
            try:
                snap, items = self.diag.run_all_diagnostics()
                err = None
            except Exception as exc:
                snap, items, err = None, [], str(exc)
            GLib.idle_add(done, snap, items, err)

        def done(snap: Optional[TelemetrySnapshot], items: List[DiagnosticItem], err: Optional[str]) -> bool:
            if self._cleaned_up:
                return False
            self._scan_busy = False
            self.scan_btn.set_sensitive(True)
            self.scan_spinner.stop()
            if err:
                self.toast_overlay.add_toast(Adw.Toast(title=f"Scan error: {err}"))
                return False
            if snap is not None:
                self._apply_telemetry_ui(snap)
            self._items = items
            self._render_summary_and_lists()
            return False

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # Rendering Cards
    # ------------------------------------------------------------------
    def _clear_box(self, box: Gtk.Box) -> None:
        ch = box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            box.remove(ch)
            ch = nxt

    def _render_summary_and_lists(self) -> None:
        score = compute_health_score(self._items)
        self.score_lbl.set_text(str(score))
        for cls in ("score-good", "score-warn", "score-bad"):
            self.score_lbl.remove_css_class(cls)
        if score >= 85:
            self.score_lbl.add_css_class("score-good")
            self.overview_headline.set_text("System Healthy")
        elif score >= 60:
            self.score_lbl.add_css_class("score-warn")
            self.overview_headline.set_text("Warnings / Optimizations Found")
        else:
            self.score_lbl.add_css_class("score-bad")
            self.overview_headline.set_text("Critical Attention Needed")

        n_err = sum(1 for i in self._items if i.status == "error")
        n_warn = sum(1 for i in self._items if i.status == "warn")
        n_opt = sum(1 for i in self._items if i.fix_available)
        n_ok = sum(1 for i in self._items if i.status == "ok")
        self.overview_counts.set_text(f"{n_err} errors · {n_warn} warnings · {n_opt} fixes available · {n_ok} OK")

        self._refresh_sleep_mode_ui()
        self._render_diagnostic_lists()

    def _make_item_card(self, item: DiagnosticItem) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        card.add_css_class("diag-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        badge = Gtk.Label(label=item.status.upper())
        badge.add_css_class("pill-status")
        badge.add_css_class(f"pill-{item.status}" if item.status in ("ok", "warn", "error", "info") else "pill-info")

        title = Gtk.Label(label=item.title, xalign=0, hexpand=True, wrap=True)
        title.add_css_class("heading")

        cat = Gtk.Label(label=item.category)
        cat.add_css_class("dim-label")

        top.append(badge)
        top.append(title)
        top.append(cat)
        card.append(top)

        summary = Gtk.Label(label=item.summary, xalign=0, wrap=True)
        card.append(summary)

        if item.current_value:
            cur = Gtk.Label(label=f"Current: {item.current_value}", xalign=0, wrap=True)
            cur.add_css_class("dim-label")
            card.append(cur)

        if item.recommended_value and item.status != "ok":
            rec = Gtk.Label(label=f"Recommended: {item.recommended_value}", xalign=0, wrap=True)
            rec.add_css_class("dim-label")
            card.append(rec)

        if item.details:
            det = Gtk.Label(label=item.details, xalign=0, wrap=True)
            det.add_css_class("dim-label")
            card.append(det)

        if item.fix_available and item.fix_command:
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, margin_top=2)
            label = item.fix_label or "Apply Fix"
            if item.requires_root:
                label = f"{label} (Root)"
            fix_btn = Gtk.Button(label=label)
            fix_btn.add_css_class("suggested-action" if not item.requires_root else "pill")
            fix_btn.add_css_class("pill")
            fix_btn.set_sensitive(not self._fix_busy)
            fix_btn.connect("clicked", lambda *_a, it=item: self._on_request_fix(it))

            copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Fix Command")
            copy_btn.add_css_class("flat")
            copy_btn.connect("clicked", lambda *_a, cmd=item.fix_command: self._copy_text(cmd, "Fix command copied"))

            actions.append(fix_btn)
            actions.append(copy_btn)
            card.append(actions)

        return card

    def _render_diagnostic_lists(self) -> None:
        self._clear_box(self.priority_list)
        priority = [i for i in self._items if i.status in ("error", "warn") or i.fix_available]
        if not priority:
            ok_lbl = Gtk.Label(label="All checks passed and optimizations are already applied.", xalign=0, wrap=True)
            ok_lbl.add_css_class("dim-label")
            self.priority_list.append(ok_lbl)
        else:
            for it in priority:
                self.priority_list.append(self._make_item_card(it))

        self._clear_box(self.diag_list)
        filtered = [
            i for i in self._items if self._category_filter == "all" or i.category == self._category_filter
        ]
        for it in filtered:
            self.diag_list.append(self._make_item_card(it))

        self._clear_box(self.opt_list)
        fixable = [i for i in self._items if i.fix_available]
        if not fixable:
            done_lbl = Gtk.Label(label="All available fixes and optimizations are applied.", xalign=0, wrap=True)
            done_lbl.add_css_class("dim-label")
            self.opt_list.append(done_lbl)
        else:
            for it in fixable:
                self.opt_list.append(self._make_item_card(it))

    # ------------------------------------------------------------------
    # Fixes, Root Dialog & Reports
    # ------------------------------------------------------------------
    def _append_log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._log_lines.append(f"[{stamp}] {msg}")
        if len(self._log_lines) > 40:
            self._log_lines = self._log_lines[-40:]
        self.log_label.set_text("\n".join(self._log_lines))

    def _copy_text(self, text: str, toast_msg: str) -> None:
        disp = Gdk.Display.get_default()
        if disp is not None:
            disp.get_clipboard().set(text)
            self.toast_overlay.add_toast(Adw.Toast(title=toast_msg))

    def _refresh_sleep_mode_ui(self) -> None:
        active_mode, persisted_mode, raw_mem = self.diag.get_sleep_mode()
        self._suppress_sleep_toggle = True
        try:
            self.sleep_deep_btn.set_active(active_mode == "deep")
            self.sleep_s2idle_btn.set_active(active_mode == "s2idle")
        finally:
            self._suppress_sleep_toggle = False

        supports_deep = "deep" in raw_mem
        for cls in ("pill-ok", "pill-info", "pill-warn"):
            self.sleep_mode_badge.remove_css_class(cls)
        if active_mode == "deep":
            self.sleep_mode_badge.set_text("DEEP")
            self.sleep_mode_badge.add_css_class("pill-ok")
            self.sleep_mode_desc.set_text(
                f"Active: deep ({raw_mem}) · Persisted: {persisted_mode}. Low standby draw with brcmfmac teardown hook."
            )
        elif active_mode == "s2idle" and not supports_deep:
            self.sleep_mode_badge.set_text("S2IDLE")
            self.sleep_mode_badge.add_css_class("pill-ok")
            self.sleep_mode_desc.set_text(
                f"Active: s2idle ({raw_mem}). Native hardware low-power suspend on this device."
            )
        elif active_mode == "s2idle":
            self.sleep_mode_badge.set_text("S2IDLE")
            self.sleep_mode_badge.add_css_class("pill-info")
            self.sleep_mode_desc.set_text(
                f"Active: s2idle ({raw_mem}) · Persisted: {persisted_mode}. Most reliable sleep; avoids RK3399 deep-sleep hangs."
            )
        else:
            self.sleep_mode_badge.set_text(active_mode.upper() or "UNKNOWN")
            self.sleep_mode_badge.add_css_class("pill-warn")
            self.sleep_mode_desc.set_text(f"Kernel mem_sleep: {raw_mem} · Persisted: {persisted_mode}.")

        can_toggle = not self._fix_busy
        self.sleep_deep_btn.set_sensitive(can_toggle and supports_deep)
        self.sleep_s2idle_btn.set_sensitive(can_toggle)

    def _on_sleep_mode_toggled(self, btn: Gtk.ToggleButton, mode: str) -> None:
        if self._suppress_sleep_toggle:
            return
        if not btn.get_active():
            self._refresh_sleep_mode_ui()
            return
        active_mode, persisted_mode, _ = self.diag.get_sleep_mode()
        if active_mode == mode and persisted_mode == mode:
            self._refresh_sleep_mode_ui()
            return
        if self._fix_busy:
            self._refresh_sleep_mode_ui()
            return
        if not self.sudo.is_unlocked:
            self._refresh_sleep_mode_ui()
            self.toast_overlay.add_toast(Adw.Toast(title="Unlock Root first to change sleep mode"))
            self.open_root_dialog()
            return

        note = (
            "Deep sleep gives the lowest standby drain (~10-25 mA) paired with the brcmfmac Wi-Fi suspend hook."
            if mode == "deep"
            else "s2idle is the most reliable suspend mode and avoids RK3399/RK818 deep-sleep hangs (higher standby drain)."
        )
        cmd = self.diag.build_sleep_mode_command(mode)
        dlg = Adw.AlertDialog.new(
            f"Switch Sleep Mode to {mode}?",
            f"{note}\n\nCommand:\n{cmd}",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("apply", f"Use {mode}")
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)

        def on_resp(_d, resp: str) -> None:
            if resp == "apply":
                self._execute_sleep_mode_switch(mode)
            else:
                self._refresh_sleep_mode_ui()

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _execute_sleep_mode_switch(self, mode: str) -> None:
        self._fix_busy = True
        self.apply_user_btn.set_sensitive(False)
        self.apply_root_btn.set_sensitive(False)
        self._refresh_sleep_mode_ui()
        self._render_diagnostic_lists()

        def work() -> None:
            ok, out = self.diag.set_sleep_mode(mode, self.sudo)
            GLib.idle_add(done, ok, out)

        def done(ok: bool, out: str) -> bool:
            if self._cleaned_up:
                return False
            self._fix_busy = False
            self.apply_user_btn.set_sensitive(True)
            self.apply_root_btn.set_sensitive(True)
            status = "OK" if ok else "FAIL"
            snippet = out.splitlines()[-1][:140] if out else ""
            self._append_log(f"[{status}] Sleep mode -> {mode}: {snippet}")
            self.toast_overlay.add_toast(
                Adw.Toast(title=f"Sleep mode set to {mode}" if ok else f"Sleep mode failed: {snippet}")
            )
            self._refresh_sleep_mode_ui()
            self.run_scan_async()
            return False

        threading.Thread(target=work, daemon=True).start()

    def open_root_dialog(self) -> None:
        if self.sudo.is_unlocked:
            dlg = Adw.AlertDialog.new(
                "Root (sudo) Unlocked",
                "Root password is held strictly in memory for PineDoctor fixes.",
            )
            dlg.add_response("keep", "Keep Unlocked")
            dlg.add_response("lock", "Lock Now")
            dlg.set_default_response("keep")
            dlg.set_close_response("keep")
            dlg.set_response_appearance("lock", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_resp(_d, resp: str) -> None:
                if resp == "lock":
                    self.sudo.lock()
                    self._refresh_root_button()
                    self.toast_overlay.add_toast(Adw.Toast(title="Root locked"))

            dlg.connect("response", on_resp)
            dlg.present(self)
            return

        dlg = Adw.Dialog(title="Unlock Root (sudo)", content_width=320, content_height=240)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        c_btn = Gtk.Button(label="Cancel")
        c_btn.connect("clicked", lambda *_: dlg.close())
        hb.pack_start(c_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=14, margin_start=14, margin_end=14)
        desc = Gtk.Label(
            label="Enter your sudo password to enable Root system fixes. Held in RAM only and never saved to disk.",
            wrap=True,
            xalign=0,
        )
        desc.add_css_class("dim-label")
        box.append(desc)

        grp = Adw.PreferencesGroup()
        pw_row = Adw.PasswordEntryRow(title="Root / sudo password")
        grp.add(pw_row)
        box.append(grp)

        err_lbl = Gtk.Label(label="", wrap=True, xalign=0.5)
        err_lbl.set_visible(False)
        box.append(err_lbl)

        unlock_btn = Gtk.Button(label="Unlock Root")
        unlock_btn.add_css_class("suggested-action")
        unlock_btn.add_css_class("pill")
        unlock_btn.set_halign(Gtk.Align.CENTER)
        box.append(unlock_btn)

        tv.set_content(box)
        dlg.set_child(tv)

        def do_unlock(*_a) -> None:
            pw = pw_row.get_text()
            unlock_btn.set_sensitive(False)

            def work() -> None:
                ok, msg = self.sudo.unlock(pw)
                GLib.idle_add(finish, ok, msg)

            def finish(ok: bool, msg: str) -> bool:
                unlock_btn.set_sensitive(True)
                if ok:
                    pw_row.set_text("")
                    dlg.close()
                    self._refresh_root_button()
                    self.toast_overlay.add_toast(Adw.Toast(title="Root unlocked (RAM only)"))
                else:
                    err_lbl.set_text(msg)
                    err_lbl.set_visible(True)
                return False

            threading.Thread(target=work, daemon=True).start()

        pw_row.connect("entry-activated", do_unlock)
        unlock_btn.connect("clicked", do_unlock)
        dlg.present(self)

    def _on_request_fix(self, item: DiagnosticItem) -> None:
        if self._fix_busy:
            return
        if item.requires_root and not self.sudo.is_unlocked:
            self.toast_overlay.add_toast(Adw.Toast(title="Unlock Root first (or copy command)"))
            self.open_root_dialog()
            return
        if item.requires_root:
            dlg = Adw.AlertDialog.new(
                f"Run Root Fix: {item.title}?",
                f"Command:\n{item.fix_command}",
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("run", "Run Fix")
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.set_response_appearance("run", Adw.ResponseAppearance.SUGGESTED)
            dlg.connect("response", lambda _d, r: self._execute_fixes([item]) if r == "run" else None)
            dlg.present(self)
        else:
            self._execute_fixes([item])

    def _apply_batch_fixes(self, requires_root: bool) -> None:
        if self._fix_busy:
            return
        targets = [i for i in self._items if i.fix_available and i.requires_root == requires_root]
        if not targets:
            self.toast_overlay.add_toast(Adw.Toast(title="No matching fixes needed"))
            return
        if requires_root and not self.sudo.is_unlocked:
            self.toast_overlay.add_toast(Adw.Toast(title="Unlock Root first"))
            self.open_root_dialog()
            return
        if requires_root:
            names = "\n".join(f"• {t.title}" for t in targets)
            dlg = Adw.AlertDialog.new(
                f"Apply {len(targets)} Root Fixes?",
                names,
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("run", "Apply All")
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.set_response_appearance("run", Adw.ResponseAppearance.SUGGESTED)
            dlg.connect("response", lambda _d, r: self._execute_fixes(targets) if r == "run" else None)
            dlg.present(self)
        else:
            self._execute_fixes(targets)

    def _execute_fixes(self, items: List[DiagnosticItem]) -> None:
        self._fix_busy = True
        self.apply_user_btn.set_sensitive(False)
        self.apply_root_btn.set_sensitive(False)
        self._render_diagnostic_lists()

        def work() -> None:
            results = []
            for it in items:
                ok, out = self.diag.apply_fix(it, self.sudo)
                results.append((it.title, ok, out))
            GLib.idle_add(done, results)

        def done(results) -> bool:
            if self._cleaned_up:
                return False
            self._fix_busy = False
            self.apply_user_btn.set_sensitive(True)
            self.apply_root_btn.set_sensitive(True)
            self._refresh_sleep_mode_ui()
            ok_n = sum(1 for _, ok, _ in results if ok)
            for title, ok, out in results:
                status = "OK" if ok else "FAIL"
                snippet = out.splitlines()[-1][:140] if out else ""
                self._append_log(f"[{status}] {title}: {snippet}")
            self.toast_overlay.add_toast(Adw.Toast(title=f"Applied {ok_n}/{len(results)} fix(es)"))
            self.run_scan_async()
            return False

        threading.Thread(target=work, daemon=True).start()

    def _on_export_report(self) -> None:
        snap = self._telemetry or self.diag.collect_telemetry()
        md = export_report_markdown(snap, self._items)
        out_path = Path.home() / f"pinedoctor-report-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        try:
            out_path.write_text(md, encoding="utf-8")
            self._copy_text(md, f"Saved {out_path.name} and copied report")
            self._append_log(f"Exported report -> {out_path}")
        except Exception as exc:
            self.toast_overlay.add_toast(Adw.Toast(title=f"Export failed: {exc}"))

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._telem_timer_id is not None:
            try:
                GLib.source_remove(self._telem_timer_id)
            except Exception:
                pass
            self._telem_timer_id = None
        self.sudo.lock()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineDoctorApp(Adw.Application):
    """Single-instance GTK4/Libadwaita PineDoctor application."""

    def __init__(self, diag: Optional[SystemDiagnostics] = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._diag = diag
        self._css_loaded = False

    def _ensure_css(self) -> None:
        if self._css_loaded:
            return
        css_path = Path(__file__).with_name("style.css")
        if css_path.exists():
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        self._css_loaded = True

    def do_activate(self) -> None:
        self._ensure_css()
        win = self.get_active_window()
        if win is None:
            win = PineDoctorWindow(self, diag=self._diag)
        win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineDoctorWindow):
            win.cleanup()
        self.quit()

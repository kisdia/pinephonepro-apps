"""Mobile GTK4 + Libadwaita UI for WireGuard VPN and Cellular Wi-Fi Hotspot."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .backend import (
    CellularStatus,
    HotspotStatus,
    WireGuardTunnel,
    build_wifi_qr_png_bytes,
    delete_wireguard,
    get_cellular_status,
    get_hotspot_status,
    import_wireguard_file,
    import_wireguard_text,
    save_hotspot_profile,
    set_cellular_enabled,
    set_wireguard_autoconnect,
    toggle_hotspot,
    toggle_wireguard,
    list_wireguard_tunnels,
)


APP_ID = "org.pinephone.PineNet"
APP_TITLE = "VPN & Hotspot"


class PineNetWindow(Adw.ApplicationWindow):
    """Responsive portrait/mobile WireGuard VPN and Wi-Fi Hotspot controller."""

    def __init__(self, app: Adw.Application, initial_tab: str = "wireguard") -> None:
        super().__init__(application=app, title=APP_TITLE)
        self.set_default_size(360, 680)
        self.set_resizable(True)

        self._busy = False
        self._suppress_switches = False
        self._wg_rows: List[Gtk.Widget] = []
        self._refresh_timer_id: Optional[int] = None
        self._cleaned_up = False
        self._hotspot_initialized = False

        self._build_ui(initial_tab)
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)

        self.refresh_all()
        self._refresh_timer_id = GLib.timeout_add_seconds(5, self._on_periodic_refresh)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self, initial_tab: str) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)
        self.set_content(self.toast_overlay)

        self.view_stack = Adw.ViewStack()

        header = Adw.HeaderBar()
        self.switcher_title = Adw.ViewSwitcherTitle(title=APP_TITLE, stack=self.view_stack)
        header.set_title_widget(self.switcher_title)

        self.refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Refresh Network Status",
        )
        self.refresh_btn.connect("clicked", lambda *_: self.refresh_all())
        header.pack_end(self.refresh_btn)

        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(self.view_stack)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        toolbar_view.add_bottom_bar(self.switcher_bar)

        self._build_wireguard_tab()
        self._build_hotspot_tab()

        if initial_tab in ("wireguard", "hotspot"):
            self.view_stack.set_visible_child_name(initial_tab)

    def _build_wireguard_tab(self) -> None:
        page = Adw.PreferencesPage()

        # Summary group
        summary_group = Adw.PreferencesGroup(title="WireGuard Status")
        self.wg_summary_row = Adw.ActionRow(
            title="No active VPN tunnel",
            subtitle="Import a .conf profile to connect securely",
        )
        self.wg_status_badge = Gtk.Label(label="Off")
        self.wg_status_badge.add_css_class("status-chip")
        self.wg_status_badge.add_css_class("status-chip-off")
        self.wg_status_badge.set_valign(Gtk.Align.CENTER)
        self.wg_summary_row.add_suffix(self.wg_status_badge)
        summary_group.add(self.wg_summary_row)
        page.add(summary_group)

        # Dynamic tunnels group
        self.wg_list_group = Adw.PreferencesGroup(
            title="WireGuard Tunnels",
            description="Profiles are managed in NetworkManager and appear in Phosh Quick Settings too.",
        )
        page.add(self.wg_list_group)

        # Actions group
        actions_group = Adw.PreferencesGroup(title="Add Profile")
        btn_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            margin_top=6,
            margin_bottom=6,
        )
        import_file_btn = Gtk.Button(label="Import .conf File")
        import_file_btn.add_css_class("suggested-action")
        import_file_btn.add_css_class("pill")
        import_file_btn.connect("clicked", lambda *_: self._on_pick_wg_file())

        paste_btn = Gtk.Button(label="Paste Config")
        paste_btn.add_css_class("pill")
        paste_btn.connect("clicked", lambda *_: self._on_open_paste_dialog())

        btn_row.append(import_file_btn)
        btn_row.append(paste_btn)
        actions_group.add(btn_row)
        page.add(actions_group)

        self.view_stack.add_titled_with_icon(
            page,
            "wireguard",
            "WireGuard",
            "network-vpn-symbolic",
        )

    def _build_hotspot_tab(self) -> None:
        page = Adw.PreferencesPage()

        # Cellular data group
        cell_group = Adw.PreferencesGroup(
            title="Cellular Internet",
            description="Enable Mobile Data to share your phone's cellular connection over the hotspot.",
        )
        self.cell_switch_row = Adw.SwitchRow(
            title="Mobile Data (Cellular)",
            subtitle="Checking modem status…",
        )
        self.cell_switch_row.connect("notify::active", self._on_cellular_switch_toggled)
        cell_group.add(self.cell_switch_row)
        page.add(cell_group)

        # Hotspot switch group
        hs_group = Adw.PreferencesGroup(
            title="Wi-Fi Hotspot",
            description="Starting a hotspot switches Wi-Fi from client mode to access point mode.",
        )
        self.hotspot_switch_row = Adw.SwitchRow(
            title="Share Internet via Hotspot",
            subtitle="Inactive",
        )
        self.hotspot_switch_row.connect("notify::active", self._on_hotspot_switch_toggled)
        hs_group.add(self.hotspot_switch_row)

        self.hotspot_clients_row = Adw.ActionRow(
            title="Connected Devices",
            subtitle="0 devices connected",
        )
        hs_group.add(self.hotspot_clients_row)
        page.add(hs_group)

        # Hotspot settings group
        cfg_group = Adw.PreferencesGroup(title="Hotspot Settings")
        self.ssid_row = Adw.EntryRow(title="Network Name (SSID)")
        cfg_group.add(self.ssid_row)

        self.psk_row = Adw.PasswordEntryRow(title="WPA2 Password (8+ chars)")
        cfg_group.add(self.psk_row)

        band_model = Gtk.StringList.new(["2.4 GHz (Best Compatibility)", "5 GHz (Faster)"])
        self.band_row = Adw.ComboRow(title="Wi-Fi Band", model=band_model)
        cfg_group.add(self.band_row)

        self.auto_cell_row = Adw.SwitchRow(
            title="Auto-enable Mobile Data",
            subtitle="Ensure cellular data turns on when starting hotspot",
        )
        self.auto_cell_row.set_active(True)
        cfg_group.add(self.auto_cell_row)

        save_box = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=8, margin_bottom=4)
        save_btn = Gtk.Button(label="Save Hotspot Settings")
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.connect("clicked", lambda *_: self._on_save_hotspot_settings())
        save_box.append(save_btn)
        cfg_group.add(save_box)
        page.add(cfg_group)

        # QR sharing group
        qr_group = Adw.PreferencesGroup(
            title="Join via QR Code",
            description="Scan with another phone or laptop camera to connect automatically.",
        )
        qr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER, margin_top=6, margin_bottom=10)
        qr_frame = Gtk.Box()
        qr_frame.add_css_class("qr-frame")
        self.qr_picture = Gtk.Picture()
        self.qr_picture.set_size_request(196, 196)
        self.qr_picture.set_can_shrink(False)
        qr_frame.append(self.qr_picture)
        qr_box.append(qr_frame)
        qr_group.add(qr_box)
        page.add(qr_group)

        self.view_stack.add_titled_with_icon(
            page,
            "hotspot",
            "Hotspot",
            "network-wireless-hotspot-symbolic",
        )

    # ------------------------------------------------------------------
    # Async Refresh & State Sync
    # ------------------------------------------------------------------
    def _run_async(self, work_fn: Callable[[], object], done_fn: Callable[[object], None]) -> None:
        self.refresh_btn.set_sensitive(False)

        def worker() -> None:
            try:
                res = work_fn()
                err = None
            except Exception as exc:
                res = None
                err = exc
            GLib.idle_add(self._finish_async, res, err, done_fn)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_async(
        self,
        res: object,
        err: Optional[Exception],
        done_fn: Callable[[object], None],
    ) -> bool:
        self.refresh_btn.set_sensitive(True)
        if err is not None:
            self.toast_overlay.add_toast(Adw.Toast(title=str(err)))
        else:
            done_fn(res)
        return False

    def _on_active_changed(self, *_args) -> None:
        if self.is_active():
            self.refresh_all()

    def _on_periodic_refresh(self) -> bool:
        if self._cleaned_up:
            return False
        if self.is_active() and not self._busy:
            self.refresh_all()
        return True

    def refresh_all(self) -> None:
        def fetch():
            return (
                list_wireguard_tunnels(),
                get_cellular_status(),
                get_hotspot_status(),
            )

        def apply(data) -> None:
            tunnels, cell, hotspot = data
            self._render_wireguard(tunnels)
            self._render_hotspot(cell, hotspot)

        self._run_async(fetch, apply)

    def _render_wireguard(self, tunnels: List[WireGuardTunnel]) -> None:
        for row in self._wg_rows:
            self.wg_list_group.remove(row)
        self._wg_rows.clear()

        active_list = [t for t in tunnels if t.active]
        self.wg_status_badge.remove_css_class("status-chip-on")
        self.wg_status_badge.remove_css_class("status-chip-off")
        if active_list:
            names = ", ".join(t.name for t in active_list)
            ips = ", ".join(t.ip_address for t in active_list if t.ip_address)
            self.wg_summary_row.set_title(f"Connected: {names}")
            self.wg_summary_row.set_subtitle(ips or "Encrypted WireGuard tunnel active")
            self.wg_status_badge.set_label("Active")
            self.wg_status_badge.add_css_class("status-chip-on")
        else:
            self.wg_summary_row.set_title("No active VPN tunnel")
            self.wg_summary_row.set_subtitle(
                "Tap a tunnel switch below to connect" if tunnels else "Import a .conf profile to connect securely"
            )
            self.wg_status_badge.set_label("Off")
            self.wg_status_badge.add_css_class("status-chip-off")

        if not tunnels:
            empty_row = Adw.ActionRow(
                title="No WireGuard profiles yet",
                subtitle="Import a .conf file or paste your config below",
            )
            self.wg_list_group.add(empty_row)
            self._wg_rows.append(empty_row)
            return

        self._suppress_switches = True
        try:
            for tun in tunnels:
                exp = Adw.ExpanderRow(title=tun.name)
                if tun.active:
                    details = [x for x in (tun.ip_address, tun.transfer_summary) if x]
                    exp.set_subtitle(" · ".join(details) if details else "Connected")
                else:
                    exp.set_subtitle("Disconnected" + (" · Autoconnect" if tun.autoconnect else ""))

                sw = Gtk.Switch(active=tun.active, valign=Gtk.Align.CENTER)
                sw.connect("notify::active", self._on_wg_switch_toggled, tun)
                exp.add_suffix(sw)

                auto_row = Adw.SwitchRow(
                    title="Auto-connect",
                    subtitle="Connect automatically on startup",
                    active=tun.autoconnect,
                )
                auto_row.connect("notify::active", self._on_wg_autoconnect_toggled, tun)
                exp.add_row(auto_row)

                del_row = Adw.ActionRow(title="Remove Tunnel")
                del_btn = Gtk.Button(label="Delete", valign=Gtk.Align.CENTER)
                del_btn.add_css_class("destructive-action")
                del_btn.connect("clicked", lambda _b, t=tun: self._confirm_delete_wg(t))
                del_row.add_suffix(del_btn)
                exp.add_row(del_row)

                self.wg_list_group.add(exp)
                self._wg_rows.append(exp)
        finally:
            self._suppress_switches = False

    def _render_hotspot(self, cell: CellularStatus, hs: HotspotStatus) -> None:
        self._suppress_switches = True
        try:
            self.cell_switch_row.set_active(cell.wwan_enabled)
            if cell.wwan_enabled:
                state_txt = f"{cell.state} ({cell.connection or cell.device or 'WWAN'})"
            else:
                state_txt = "Mobile data radio is turned off"
            self.cell_switch_row.set_subtitle(state_txt)

            self.hotspot_switch_row.set_active(hs.active)
            if hs.active:
                ip_part = f" · {hs.ip_address}" if hs.ip_address else ""
                self.hotspot_switch_row.set_subtitle(f"Broadcasting '{hs.ssid}'{ip_part}")
            else:
                self.hotspot_switch_row.set_subtitle(f"Ready ('{hs.ssid}')")

            c_label = "1 device connected" if hs.client_count == 1 else f"{hs.client_count} devices connected"
            self.hotspot_clients_row.set_subtitle(c_label if hs.active else "Hotspot is off")

            # Populate editable fields cleanly without clobbering user edits mid-typing
            if not self._hotspot_initialized:
                self.ssid_row.set_text(hs.ssid)
                self.psk_row.set_text(hs.password)
                self.band_row.set_selected(1 if hs.band == "a" else 0)
                self._hotspot_initialized = True
                self._update_qr_preview(hs.ssid, hs.password)
        finally:
            self._suppress_switches = False

    def _update_qr_preview(self, ssid: str, password: str) -> None:
        if not ssid or len(password) < 8:
            return
        try:
            png_bytes = build_wifi_qr_png_bytes(ssid, password)
            tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png_bytes))
            self.qr_picture.set_paintable(tex)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # WireGuard Handlers
    # ------------------------------------------------------------------
    def _on_wg_switch_toggled(self, sw: Gtk.Switch, _pspec, tun: WireGuardTunnel) -> None:
        if self._suppress_switches:
            return
        desired = sw.get_active()
        self._busy = True

        def work():
            return toggle_wireguard(tun.uuid, desired)

        def done(res) -> None:
            self._busy = False
            ok, msg = res
            self.toast_overlay.add_toast(Adw.Toast(title=msg))
            if not ok:
                self.refresh_all()
            else:
                GLib.timeout_add(400, lambda: (self.refresh_all(), False)[1])

        self._run_async(work, done)

    def _on_wg_autoconnect_toggled(self, row: Adw.SwitchRow, _pspec, tun: WireGuardTunnel) -> None:
        if self._suppress_switches:
            return
        desired = row.get_active()
        self._run_async(
            lambda: set_wireguard_autoconnect(tun.uuid, desired),
            lambda res: self.toast_overlay.add_toast(Adw.Toast(title=res[1])),
        )

    def _confirm_delete_wg(self, tun: WireGuardTunnel) -> None:
        dlg = Adw.AlertDialog.new(
            f"Delete '{tun.name}'?",
            "This removes the WireGuard VPN configuration from NetworkManager.",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_resp(_d, resp: str) -> None:
            if resp == "delete":
                self._run_async(
                    lambda: delete_wireguard(tun.uuid),
                    lambda res: (
                        self.toast_overlay.add_toast(Adw.Toast(title=res[1])),
                        self.refresh_all(),
                    ),
                )

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_pick_wg_file(self) -> None:
        dlg = Gtk.FileDialog(title="Select WireGuard .conf File")
        flt = Gtk.FileFilter()
        flt.set_name("WireGuard Config (*.conf)")
        flt.add_pattern("*.conf")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dlg.set_filters(filters)
        dlg.set_default_filter(flt)

        def on_selected(dialog: Gtk.FileDialog, async_res: Gio.AsyncResult) -> None:
            try:
                gfile = dialog.open_finish(async_res)
            except Exception:
                return
            path = gfile.get_path() if gfile else None
            if not path:
                return
            self._run_async(
                lambda: import_wireguard_file(path),
                lambda res: (
                    self.toast_overlay.add_toast(Adw.Toast(title=res[1])),
                    self.refresh_all(),
                ),
            )

        dlg.open(self, None, on_selected)

    def _on_open_paste_dialog(self) -> None:
        dlg = Adw.Dialog(title="Paste WireGuard Config", content_width=340, content_height=460)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dlg.close())
        hb.pack_start(cancel_btn)

        imp_btn = Gtk.Button(label="Import")
        imp_btn.add_css_class("suggested-action")
        hb.pack_end(imp_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        group = Adw.PreferencesGroup()
        name_row = Adw.EntryRow(title="Tunnel Name (e.g. wg0)")
        name_row.set_text("wg0")
        group.add(name_row)
        box.append(group)

        lbl = Gtk.Label(label="WireGuard Configuration (.conf)", xalign=0)
        lbl.add_css_class("dim-label")
        box.append(lbl)

        text_view = Gtk.TextView()
        text_view.add_css_class("wg-paste-view")
        text_view.set_monospace(True)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.get_buffer().set_text("[Interface]\nPrivateKey = \nAddress = \n\n[Peer]\nPublicKey = \nEndpoint = \nAllowedIPs = 0.0.0.0/0, ::/0\n")

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_has_frame(True)
        scr.set_child(text_view)
        box.append(scr)

        tv.set_content(box)
        dlg.set_child(tv)

        def on_import(*_a) -> None:
            buf = text_view.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
            tname = name_row.get_text()
            dlg.close()
            self._run_async(
                lambda: import_wireguard_text(tname, text),
                lambda res: (
                    self.toast_overlay.add_toast(Adw.Toast(title=res[1])),
                    self.refresh_all(),
                ),
            )

        imp_btn.connect("clicked", on_import)
        dlg.present(self)

    # ------------------------------------------------------------------
    # Hotspot & Cellular Handlers
    # ------------------------------------------------------------------
    def _on_cellular_switch_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._suppress_switches:
            return
        desired = row.get_active()
        self._busy = True

        def done(res) -> None:
            self._busy = False
            self.toast_overlay.add_toast(Adw.Toast(title=res[1]))
            GLib.timeout_add(600, lambda: (self.refresh_all(), False)[1])

        self._run_async(lambda: set_cellular_enabled(desired), done)

    def _on_hotspot_switch_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._suppress_switches:
            return
        desired = row.get_active()
        ssid = self.ssid_row.get_text().strip()
        psk = self.psk_row.get_text()
        band = "a" if self.band_row.get_selected() == 1 else "bg"
        ensure_cell = self.auto_cell_row.get_active()
        self._busy = True

        def done(res) -> None:
            self._busy = False
            ok, msg = res
            self.toast_overlay.add_toast(Adw.Toast(title=msg))
            if ok:
                self._update_qr_preview(ssid, psk)
            GLib.timeout_add(700, lambda: (self.refresh_all(), False)[1])

        self._run_async(lambda: toggle_hotspot(desired, ssid, psk, band, ensure_cell), done)

    def _on_save_hotspot_settings(self) -> None:
        ssid = self.ssid_row.get_text().strip()
        psk = self.psk_row.get_text()
        band = "a" if self.band_row.get_selected() == 1 else "bg"

        def done(res) -> None:
            ok, msg = res
            self.toast_overlay.add_toast(Adw.Toast(title=msg))
            if ok:
                self._update_qr_preview(ssid, psk)
                self.refresh_all()

        self._run_async(lambda: save_hotspot_profile(ssid=ssid, password=psk, band=band), done)

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._refresh_timer_id is not None:
            try:
                GLib.source_remove(self._refresh_timer_id)
            except Exception:
                pass
            self._refresh_timer_id = None

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineNetApp(Adw.Application):
    """Single-instance GTK4/Adwaita application for WireGuard & Hotspot."""

    def __init__(self, initial_tab: str = "wireguard") -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self._initial_tab = initial_tab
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
        self._css_loaded = True

    def do_activate(self) -> None:
        self._ensure_css()
        win = self.get_active_window()
        if win is None:
            win = PineNetWindow(self, initial_tab=self._initial_tab)
            win.present()
        else:
            win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineNetWindow):
            win.cleanup()
        self.quit()

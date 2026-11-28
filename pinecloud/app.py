"""Mobile-first GTK4 + Libadwaita Nextcloud and Nextcloud Talk apps using WebKitGTK 6.0."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit

from .config import (
    build_target_url,
    load_config,
    normalize_server_url,
    probe_nextcloud_status,
    save_config,
)


@dataclass(frozen=True)
class AppProfile:
    """Profile describing either Nextcloud or Nextcloud Talk mode."""

    mode: str
    app_id: str
    title: str
    subtitle: str
    default_path: str
    data_subdir: str
    icon_name: str
    zoom_key: str


PROFILES: Dict[str, AppProfile] = {
    "nextcloud": AppProfile(
        mode="nextcloud",
        app_id="org.pinephone.PineCloud",
        title="Nextcloud",
        subtitle="Files, Photos, Calendar, Contacts & Notes",
        default_path="/",
        data_subdir="nextcloud",
        icon_name="org.pinephone.PineCloud",
        zoom_key="zoom_nextcloud",
    ),
    "talk": AppProfile(
        mode="talk",
        app_id="org.pinephone.PineTalk",
        title="Nextcloud Talk",
        subtitle="Messaging, Audio & Video Calls",
        default_path="/index.php/apps/spreed/",
        data_subdir="talk",
        icon_name="org.pinephone.PineTalk",
        zoom_key="zoom_talk",
    ),
}


def _origin_from_uri(uri: str) -> str:
    parsed = urllib.parse.urlsplit(uri or "")
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _hostname_from_uri(uri: str) -> str:
    parsed = urllib.parse.urlsplit(uri or "")
    return (parsed.hostname or "").lower()


def _dedupe_download_path(directory: Path, filename: str) -> Path:
    safe_name = os.path.basename(filename or "download") or "download"
    candidate = directory / safe_name
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        alt = directory / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
        idx += 1


class PineCloudWindow(Adw.ApplicationWindow):
    """Responsive mobile-friendly Nextcloud / Nextcloud Talk browser window."""

    def __init__(
        self,
        app: Adw.Application,
        profile: AppProfile,
        override_url: Optional[str] = None,
    ) -> None:
        super().__init__(application=app, title=profile.title)
        self.profile = profile
        self.config = load_config()
        self._override_url = (override_url or "").strip()

        self._cleaned_up = False
        self._inhibit_cookie = 0
        self._ss_cookie = 0
        self._is_fullscreen = False
        self._last_failed_uri = ""
        self._pending_probe_token = 0

        self.add_css_class("pinecloud-window")
        self.set_default_size(360, 680)
        self.set_resizable(True)

        self._build_ui()
        self._setup_actions()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::fullscreened", self._on_fullscreen_changed)

        initial_uri = self._get_start_url()
        if initial_uri:
            self.load_url(initial_uri)
        else:
            self.show_setup()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(self.toolbar_view)
        self.set_content(self.toast_overlay)

        # Compact mobile HeaderBar
        self.header_bar = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle(title=self.profile.title, subtitle="")
        self.header_bar.set_title_widget(self.window_title)

        self.back_btn = Gtk.Button(
            icon_name="go-previous-symbolic",
            tooltip_text="Back",
        )
        self.back_btn.set_sensitive(False)
        self.back_btn.connect("clicked", lambda *_: self.webview.go_back())
        self.header_bar.pack_start(self.back_btn)

        self.home_btn = Gtk.Button(
            icon_name="go-home-symbolic",
            tooltip_text=f"Go to {self.profile.title} Home",
        )
        self.home_btn.connect("clicked", self._on_go_home)
        self.header_bar.pack_start(self.home_btn)

        self.reload_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Reload",
        )
        self.reload_btn.connect("clicked", lambda *_: self._reload_or_retry())
        self.header_bar.pack_end(self.reload_btn)

        self.menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            tooltip_text="Menu",
            menu_model=self._build_menu_model(),
        )
        self.header_bar.pack_end(self.menu_btn)

        self.toolbar_view.add_top_bar(self.header_bar)

        # Main Stack ("setup", "webview", "error")
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.toolbar_view.set_content(self.stack)

        self._build_setup_page()
        self._build_webview_page()
        self._build_error_page()

    def _build_menu_model(self) -> Gio.Menu:
        root = Gio.Menu()

        nav_sec = Gio.Menu()
        if self.profile.mode == "nextcloud":
            for label, path in (
                ("Files", "/index.php/apps/files/"),
                ("Photos", "/index.php/apps/photos/"),
                ("Calendar", "/index.php/apps/calendar/"),
                ("Contacts", "/index.php/apps/contacts/"),
                ("Notes", "/index.php/apps/notes/"),
                ("Dashboard", "/index.php/apps/dashboard/"),
            ):
                item = Gio.MenuItem.new(label, "win.open-path")
                item.set_action_and_target_value("win.open-path", GLib.Variant("s", path))
                nav_sec.append_item(item)
            nav_sec.append("Open Nextcloud Talk", "win.open-companion")
        else:
            item = Gio.MenuItem.new("Chats & Calls", "win.open-path")
            item.set_action_and_target_value("win.open-path", GLib.Variant("s", "/index.php/apps/spreed/"))
            nav_sec.append_item(item)
            nav_sec.append("Open Nextcloud", "win.open-companion")
        root.append_section("Navigate", nav_sec)

        view_sec = Gio.Menu()
        view_sec.append("Zoom In", "win.zoom-in")
        view_sec.append("Reset Zoom (100%)", "win.zoom-reset")
        view_sec.append("Zoom Out", "win.zoom-out")
        view_sec.append("Toggle Fullscreen", "win.toggle-fullscreen")
        root.append_section("View", view_sec)

        cfg_sec = Gio.Menu()
        cfg_sec.append("Server Settings…", "win.server-settings")
        root.append_section(None, cfg_sec)
        return root

    def _build_setup_page(self) -> None:
        clamp = Adw.Clamp(maximum_size=420, margin_top=12, margin_bottom=16, margin_start=14, margin_end=14)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.add_css_class("pinecloud-setup-box")
        clamp.set_child(outer)

        status = Adw.StatusPage()
        status.set_icon_name(self.profile.icon_name)
        status.set_title(f"Connect to {self.profile.title}")
        status.set_description(
            "Enter your Nextcloud server address below. Once connected, your session stays signed in."
        )
        status.set_vexpand(False)
        outer.append(status)

        group = Adw.PreferencesGroup()
        self.setup_url_row = Adw.EntryRow(title="Nextcloud Server URL")
        self.setup_url_row.set_input_purpose(Gtk.InputPurpose.URL)
        self.setup_url_row.connect("entry-activated", lambda *_: self._on_setup_connect())
        group.add(self.setup_url_row)

        self.setup_tls_row = Adw.SwitchRow(
            title="Allow self-signed HTTPS",
            subtitle="Trust custom/self-signed certificates on this server",
        )
        group.add(self.setup_tls_row)
        outer.append(group)

        self.setup_status_label = Gtk.Label(label="", wrap=True, xalign=0.5)
        self.setup_status_label.set_visible(False)
        outer.append(self.setup_status_label)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        self.setup_spinner = Gtk.Spinner()
        self.setup_spinner.set_visible(False)

        self.setup_connect_btn = Gtk.Button(label="Connect")
        self.setup_connect_btn.add_css_class("suggested-action")
        self.setup_connect_btn.add_css_class("pill")
        self.setup_connect_btn.connect("clicked", lambda *_: self._on_setup_connect())

        btn_row.append(self.setup_spinner)
        btn_row.append(self.setup_connect_btn)
        outer.append(btn_row)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(clamp)
        self.stack.add_named(scroll, "setup")

    def _build_webview_page(self) -> None:
        data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pinecloud"
        cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pinecloud"
        data_dir = data_root / f"{self.profile.data_subdir}-data"
        cache_dir = cache_root / f"{self.profile.data_subdir}-cache"
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)

        # Isolated NetworkSession per app prevents SQLite lock clashes when Nextcloud & Talk run side-by-side
        self.network_session = WebKit.NetworkSession.new(str(data_dir), str(cache_dir))
        self.network_session.set_persistent_credential_storage_enabled(True)
        self.network_session.connect("download-started", self._on_download_started)

        cookie_mgr = self.network_session.get_cookie_manager()
        cookie_db = data_dir / "cookies.sqlite"
        cookie_mgr.set_persistent_storage(str(cookie_db), WebKit.CookiePersistentStorage.SQLITE)
        cookie_mgr.set_accept_policy(WebKit.CookieAcceptPolicy.ALWAYS)

        settings = WebKit.Settings()
        self._apply_setting(settings, "enable-javascript", True)
        self._apply_setting(settings, "enable-media", True)
        self._apply_setting(settings, "enable-media-stream", True)
        self._apply_setting(settings, "enable-webrtc", True)
        self._apply_setting(settings, "enable-mediasource", True)
        self._apply_setting(settings, "enable-encrypted-media", True)
        self._apply_setting(settings, "enable-media-capabilities", True)
        self._apply_setting(settings, "enable-back-forward-navigation-gestures", True)
        self._apply_setting(settings, "enable-smooth-scrolling", True)
        self._apply_setting(settings, "media-playback-requires-user-gesture", False)
        self._apply_setting(
            settings,
            "hardware-acceleration-policy",
            WebKit.HardwareAccelerationPolicy.ALWAYS,
        )

        self.webview = WebKit.WebView(network_session=self.network_session, settings=settings)
        self.webview.set_vexpand(True)
        self.webview.set_hexpand(True)

        zoom_val = float(self.config.get(self.profile.zoom_key, 1.0) or 1.0)
        zoom_val = max(0.6, min(1.8, zoom_val))
        self.webview.set_zoom_level(zoom_val)

        self.webview.connect("load-changed", self._on_load_changed)
        self.webview.connect("load-failed", self._on_load_failed)
        self.webview.connect("load-failed-with-tls-errors", self._on_tls_failed)
        self.webview.connect("permission-request", self._on_permission_request)
        self.webview.connect("show-notification", self._on_show_notification)
        self.webview.connect("create", self._on_create_webview)
        self.webview.connect("decide-policy", self._on_decide_policy)
        self.webview.connect("web-process-terminated", self._on_web_process_terminated)
        self.webview.connect("notify::estimated-load-progress", self._on_progress_changed)
        self.webview.connect("notify::title", self._on_title_changed)
        self.webview.connect("notify::uri", self._on_uri_changed)
        self.webview.connect("notify::microphone-capture-state", self._on_media_state_changed)
        self.webview.connect("notify::camera-capture-state", self._on_media_state_changed)
        self.webview.connect("notify::is-playing-audio", self._on_media_state_changed)

        overlay = Gtk.Overlay()
        overlay.set_child(self.webview)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class("pinecloud-progress")
        self.progress_bar.set_valign(Gtk.Align.START)
        self.progress_bar.set_halign(Gtk.Align.FILL)
        self.progress_bar.set_can_target(False)
        self.progress_bar.set_visible(False)
        overlay.add_overlay(self.progress_bar)

        self.exit_fs_btn = Gtk.Button(
            icon_name="view-restore-symbolic",
            tooltip_text="Exit Fullscreen",
        )
        self.exit_fs_btn.add_css_class("fullscreen-exit-btn")
        self.exit_fs_btn.set_halign(Gtk.Align.END)
        self.exit_fs_btn.set_valign(Gtk.Align.START)
        self.exit_fs_btn.set_visible(False)
        self.exit_fs_btn.connect("clicked", lambda *_: self.unfullscreen())
        overlay.add_overlay(self.exit_fs_btn)

        self.stack.add_named(overlay, "webview")

    def _build_error_page(self) -> None:
        self.error_page = Adw.StatusPage()
        self.error_page.set_icon_name("network-error-symbolic")
        self.error_page.set_title("Couldn't Reach Server")
        self.error_page.set_description("Check your internet connection or Nextcloud server address.")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        retry_btn = Gtk.Button(label="Retry")
        retry_btn.add_css_class("suggested-action")
        retry_btn.add_css_class("pill")
        retry_btn.connect("clicked", lambda *_: self._reload_or_retry())

        settings_btn = Gtk.Button(label="Server Settings")
        settings_btn.add_css_class("pill")
        settings_btn.connect("clicked", lambda *_: self.open_server_settings())

        box.append(retry_btn)
        box.append(settings_btn)
        self.error_page.set_child(box)
        self.stack.add_named(self.error_page, "error")

    @staticmethod
    def _apply_setting(settings: WebKit.Settings, prop_name: str, value: object) -> None:
        if settings.find_property(prop_name) is not None:
            settings.set_property(prop_name, value)

    def _setup_actions(self) -> None:
        act_path = Gio.SimpleAction.new("open-path", GLib.VariantType.new("s"))
        act_path.connect("activate", self._on_action_open_path)
        self.add_action(act_path)

        act_comp = Gio.SimpleAction.new("open-companion", None)
        act_comp.connect("activate", self._on_action_open_companion)
        self.add_action(act_comp)

        for name, delta in (("zoom-in", 0.1), ("zoom-out", -0.1), ("zoom-reset", 0.0)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", self._on_action_zoom, delta)
            self.add_action(act)

        act_fs = Gio.SimpleAction.new("toggle-fullscreen", None)
        act_fs.connect("activate", lambda *_: self.unfullscreen() if self._is_fullscreen else self.fullscreen())
        self.add_action(act_fs)

        act_settings = Gio.SimpleAction.new("server-settings", None)
        act_settings.connect("activate", lambda *_: self.open_server_settings())
        self.add_action(act_settings)

        act_present = Gio.SimpleAction.new("present", None)
        act_present.connect("activate", lambda *_: self.present())
        self.add_action(act_present)

    # ------------------------------------------------------------------
    # URL & Navigation
    # ------------------------------------------------------------------
    def _get_configured_base_url(self) -> str:
        self.config = load_config()
        if self.profile.mode == "talk":
            talk_url = (self.config.get("talk_server_url") or "").strip()
            if talk_url:
                return talk_url
        return (self.config.get("server_url") or "").strip()

    def _get_start_url(self) -> str:
        if self._override_url:
            return self._override_url
        base = self._get_configured_base_url()
        if not base:
            return ""
        return build_target_url(base, self.profile.default_path)

    def _get_configured_host(self) -> str:
        if self._override_url:
            return _hostname_from_uri(self._override_url)
        return _hostname_from_uri(self._get_configured_base_url())

    def show_setup(self) -> None:
        self.config = load_config()
        current_base = self._get_configured_base_url()
        self.setup_url_row.set_text(current_base)
        self.setup_tls_row.set_active(bool(self.config.get("allow_insecure_tls", False)))
        self.setup_status_label.set_visible(False)
        self.window_title.set_subtitle("Setup")
        self.stack.set_visible_child_name("setup")

    def load_url(self, url: str) -> None:
        self._last_failed_uri = ""
        self.stack.set_visible_child_name("webview")
        self.webview.load_uri(url)

    def _on_go_home(self, *_args) -> None:
        start = self._get_start_url()
        if start:
            self.load_url(start)
        else:
            self.show_setup()

    def _reload_or_retry(self) -> None:
        if self.stack.get_visible_child_name() == "error" and self._last_failed_uri:
            self.load_url(self._last_failed_uri)
        elif self.stack.get_visible_child_name() == "webview":
            self.webview.reload()
        else:
            self._on_go_home()

    def _on_setup_connect(self) -> None:
        raw = self.setup_url_row.get_text()
        try:
            normalized = normalize_server_url(raw)
        except ValueError as exc:
            self.setup_status_label.remove_css_class("pinecloud-status-ok")
            self.setup_status_label.add_css_class("pinecloud-status-error")
            self.setup_status_label.set_text(str(exc))
            self.setup_status_label.set_visible(True)
            return

        allow_insecure = self.setup_tls_row.get_active()
        self.setup_connect_btn.set_sensitive(False)
        self.setup_spinner.set_visible(True)
        self.setup_spinner.start()
        self.setup_status_label.remove_css_class("pinecloud-status-error")
        self.setup_status_label.remove_css_class("pinecloud-status-ok")
        self.setup_status_label.set_text("Checking server…")
        self.setup_status_label.set_visible(True)

        self._pending_probe_token += 1
        token = self._pending_probe_token

        def worker() -> None:
            ok, msg = probe_nextcloud_status(normalized, verify_tls=not allow_insecure)
            GLib.idle_add(self._finish_setup_connect, token, normalized, allow_insecure, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_setup_connect(
        self,
        token: int,
        normalized: str,
        allow_insecure: bool,
        ok: bool,
        msg: str,
    ) -> bool:
        if token != self._pending_probe_token:
            return False
        self.setup_spinner.stop()
        self.setup_spinner.set_visible(False)
        self.setup_connect_btn.set_sensitive(True)

        cfg = load_config()
        if self.profile.mode == "talk" and cfg.get("server_url"):
            # If global server_url already exists and user specifically set another URL in Talk,
            # update talk_server_url if different, otherwise keep them unified.
            if cfg["server_url"] != normalized:
                cfg["talk_server_url"] = normalized
            else:
                cfg["talk_server_url"] = ""
        else:
            cfg["server_url"] = normalized
        cfg["allow_insecure_tls"] = allow_insecure
        host = _hostname_from_uri(normalized)
        if allow_insecure and host:
            trusted = list(cfg.get("trusted_hosts", []))
            if host not in trusted:
                trusted.append(host)
                cfg["trusted_hosts"] = trusted
        save_config(cfg)
        self.config = cfg

        if ok:
            self.toast_overlay.add_toast(Adw.Toast(title=f"Connected: {msg}"))
        else:
            # Non-fatal: server might be behind reverse-proxy/SSO login that blocks status.php
            self.toast_overlay.add_toast(Adw.Toast(title=f"Opening login ({msg})"))

        target = build_target_url(normalized, self.profile.default_path)
        self.load_url(target)
        return False

    # ------------------------------------------------------------------
    # Menu Actions & Server Settings Dialog
    # ------------------------------------------------------------------
    def _on_action_open_path(self, _action: Gio.SimpleAction, param: GLib.Variant) -> None:
        base = self._get_configured_base_url()
        if not base:
            self.show_setup()
            return
        self.load_url(build_target_url(base, param.get_string()))

    def _on_action_open_companion(self, *_args) -> None:
        cmd = "/usr/local/bin/pinetalk" if self.profile.mode == "nextcloud" else "/usr/local/bin/pinecloud"
        if os.path.exists(cmd):
            subprocess.Popen([cmd], start_new_session=True)
        else:
            other_mode = "talk" if self.profile.mode == "nextcloud" else "nextcloud"
            subprocess.Popen([sys.executable, "-m", "pinecloud.main", other_mode], start_new_session=True)

    def _on_action_zoom(self, _action: Gio.SimpleAction, _param, delta: float) -> None:
        if delta == 0.0:
            new_zoom = 1.0
        else:
            new_zoom = round(max(0.6, min(1.8, self.webview.get_zoom_level() + delta)), 2)
        self.webview.set_zoom_level(new_zoom)
        cfg = load_config()
        cfg[self.profile.zoom_key] = new_zoom
        save_config(cfg)
        self.config = cfg
        self.toast_overlay.add_toast(Adw.Toast(title=f"Zoom: {int(round(new_zoom * 100))}%"))

    def open_server_settings(self) -> None:
        self.config = load_config()
        dlg = Adw.PreferencesDialog(title="Server Settings")
        page = Adw.PreferencesPage()

        conn_group = Adw.PreferencesGroup(
            title="Server Connection",
            description="Nextcloud and Nextcloud Talk share your main server URL automatically.",
        )
        server_row = Adw.EntryRow(title="Nextcloud Server URL")
        server_row.set_input_purpose(Gtk.InputPurpose.URL)
        server_row.set_text(self.config.get("server_url", ""))
        conn_group.add(server_row)

        talk_row = Adw.EntryRow(title="Talk URL Override (optional)")
        talk_row.set_input_purpose(Gtk.InputPurpose.URL)
        talk_row.set_text(self.config.get("talk_server_url", ""))
        conn_group.add(talk_row)

        tls_row = Adw.SwitchRow(
            title="Allow self-signed HTTPS",
            subtitle="Trust custom certificates for your server",
        )
        tls_row.set_active(bool(self.config.get("allow_insecure_tls", False)))
        conn_group.add(tls_row)
        page.add(conn_group)

        call_group = Adw.PreferencesGroup(title="Calls & Session")
        awake_row = Adw.SwitchRow(
            title="Keep screen awake in calls",
            subtitle="Prevent screen lock while mic or camera is active",
        )
        awake_row.set_active(bool(self.config.get("keep_awake_in_calls", True)))
        call_group.add(awake_row)

        save_btn = Gtk.Button(label="Save & Open")
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.set_halign(Gtk.Align.CENTER)
        save_btn.set_margin_top(10)

        clear_btn = Gtk.Button(label="Reset Saved Permissions & Cookies")
        clear_btn.add_css_class("destructive-action")
        clear_btn.add_css_class("pill")
        clear_btn.set_halign(Gtk.Align.CENTER)
        clear_btn.set_margin_top(8)

        action_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        action_box.append(save_btn)
        action_box.append(clear_btn)
        call_group.add(action_box)
        page.add(call_group)
        dlg.add(page)

        def on_save(_btn) -> None:
            raw_main = server_row.get_text().strip()
            raw_talk = talk_row.get_text().strip()
            try:
                norm_main = normalize_server_url(raw_main) if raw_main else ""
                norm_talk = normalize_server_url(raw_talk) if raw_talk else ""
            except ValueError as exc:
                self.toast_overlay.add_toast(Adw.Toast(title=str(exc)))
                return

            cfg = load_config()
            cfg["server_url"] = norm_main
            cfg["talk_server_url"] = norm_talk
            cfg["allow_insecure_tls"] = tls_row.get_active()
            cfg["keep_awake_in_calls"] = awake_row.get_active()
            save_config(cfg)
            self.config = cfg
            self._update_inhibit_state()
            dlg.close()
            start = self._get_start_url()
            if start:
                self.load_url(start)
            else:
                self.show_setup()

        def on_clear(_btn) -> None:
            cfg = load_config()
            cfg["trusted_hosts"] = []
            cfg["allowed_media_origins"] = []
            save_config(cfg)
            self.config = cfg
            data_mgr = self.network_session.get_website_data_manager()
            if data_mgr is not None:
                data_mgr.clear(WebKit.WebsiteDataTypes.ALL, 0, None, None, None)
            self.toast_overlay.add_toast(Adw.Toast(title="Session cookies and permissions cleared"))
            dlg.close()
            self._on_go_home()

        save_btn.connect("clicked", on_save)
        clear_btn.connect("clicked", on_clear)
        dlg.present(self)

    # ------------------------------------------------------------------
    # WebView Signals & Integration
    # ------------------------------------------------------------------
    def _on_progress_changed(self, webview: WebKit.WebView, _pspec) -> None:
        prog = float(webview.get_estimated_load_progress())
        self.progress_bar.set_fraction(prog)
        self.progress_bar.set_visible(webview.is_loading() and 0.0 < prog < 1.0)

    def _on_title_changed(self, webview: WebKit.WebView, _pspec) -> None:
        title = (webview.get_title() or "").strip()
        if title and self.stack.get_visible_child_name() == "webview":
            self.window_title.set_subtitle(title[:60])

    def _on_uri_changed(self, webview: WebKit.WebView, _pspec) -> None:
        self.back_btn.set_sensitive(webview.can_go_back())

    def _on_load_changed(self, webview: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        self.back_btn.set_sensitive(webview.can_go_back())
        if event == WebKit.LoadEvent.FINISHED:
            self.progress_bar.set_visible(False)

    def _on_load_failed(
        self,
        _webview: WebKit.WebView,
        _event: WebKit.LoadEvent,
        failing_uri: str,
        error: GLib.Error,
    ) -> bool:
        # Ignore benign cancelled/frame-load interruptions (WebKitError 102/302 or Gio cancelled)
        if error is not None and error.code in (302, 204):
            return False
        self._last_failed_uri = failing_uri or self._get_start_url()
        msg = error.message if error is not None else "Connection failed."
        self.error_page.set_description(f"{failing_uri}\n\n{msg}")
        self.stack.set_visible_child_name("error")
        return True

    def _on_tls_failed(
        self,
        _webview: WebKit.WebView,
        failing_uri: str,
        certificate: Gio.TlsCertificate,
        errors: Gio.TlsCertificateFlags,
    ) -> bool:
        host = _hostname_from_uri(failing_uri)
        cfg = load_config()
        trusted_hosts = cfg.get("trusted_hosts", [])
        if host and (cfg.get("allow_insecure_tls") or host in trusted_hosts):
            self.network_session.allow_tls_certificate_for_host(certificate, host)
            self.load_url(failing_uri)
            return True

        dlg = Adw.AlertDialog.new(
            "Untrusted HTTPS Certificate",
            f"The server certificate for {host or failing_uri} could not be verified ({errors}).\n\nTrust this certificate for your server?",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("trust", "Trust & Connect")
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.set_response_appearance("trust", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_choice(_dlg, resp: str) -> None:
            if resp == "trust" and host:
                latest = load_config()
                hosts = list(latest.get("trusted_hosts", []))
                if host not in hosts:
                    hosts.append(host)
                    latest["trusted_hosts"] = hosts
                    save_config(latest)
                self.config = latest
                self.network_session.allow_tls_certificate_for_host(certificate, host)
                self.load_url(failing_uri)

        dlg.connect("response", on_choice)
        dlg.present(self)
        return True

    def _on_permission_request(
        self,
        webview: WebKit.WebView,
        request: WebKit.PermissionRequest,
    ) -> bool:
        current_uri = webview.get_uri() or ""
        origin = _origin_from_uri(current_uri)
        host = _hostname_from_uri(current_uri)
        configured_host = self._get_configured_host()
        same_server = bool(host and configured_host and host == configured_host)

        if isinstance(request, WebKit.NotificationPermissionRequest):
            if same_server or not configured_host:
                request.allow()
            else:
                request.deny()
            return True

        if isinstance(request, WebKit.DeviceInfoPermissionRequest):
            if same_server or not configured_host:
                request.allow()
            else:
                request.deny()
            return True

        if isinstance(request, WebKit.UserMediaPermissionRequest):
            cfg = load_config()
            if origin and origin in cfg.get("allowed_media_origins", []):
                request.allow()
                return True

            wants_audio = bool(request.get_property("is-for-audio-device"))
            wants_video = bool(request.get_property("is-for-video-device"))
            if wants_audio and wants_video:
                media_desc = "microphone and camera"
            elif wants_video:
                media_desc = "camera"
            else:
                media_desc = "microphone"

            dlg = Adw.AlertDialog.new(
                f"Allow {media_desc.title()}?",
                f"{host or 'This Nextcloud server'} wants to access your {media_desc} for a Talk call.",
            )
            dlg.add_response("deny", "Deny")
            dlg.add_response("once", "Allow Once")
            dlg.add_response("always", "Always Allow")
            dlg.set_default_response("always")
            dlg.set_close_response("deny")
            dlg.set_response_appearance("always", Adw.ResponseAppearance.SUGGESTED)

            def on_media_resp(_dlg, resp: str) -> None:
                if resp == "always":
                    if origin:
                        latest = load_config()
                        origins = list(latest.get("allowed_media_origins", []))
                        if origin not in origins:
                            origins.append(origin)
                            latest["allowed_media_origins"] = origins
                            save_config(latest)
                        self.config = latest
                    request.allow()
                elif resp == "once":
                    request.allow()
                else:
                    request.deny()

            dlg.connect("response", on_media_resp)
            dlg.present(self)
            return True

        if isinstance(request, WebKit.GeolocationPermissionRequest):
            dlg = Adw.AlertDialog.new(
                "Allow Location Access?",
                f"{host or 'This site'} wants to access your location.",
            )
            dlg.add_response("deny", "Deny")
            dlg.add_response("allow", "Allow")
            dlg.set_default_response("deny")
            dlg.set_close_response("deny")

            def on_geo_resp(_dlg, resp: str) -> None:
                if resp == "allow":
                    request.allow()
                else:
                    request.deny()

            dlg.connect("response", on_geo_resp)
            dlg.present(self)
            return True

        request.deny()
        return True

    def _on_show_notification(
        self,
        _webview: WebKit.WebView,
        notification: WebKit.Notification,
    ) -> bool:
        app = self.get_application()
        if app is None:
            return False
        title = notification.get_title() or self.profile.title
        body = notification.get_body() or ""
        g_notif = Gio.Notification.new(title)
        if body:
            g_notif.set_body(body)
        g_notif.set_default_action("app.present")
        notif_id = f"{self.profile.app_id}:{notification.get_id()}"
        app.send_notification(notif_id, g_notif)
        notification.connect("clicked", lambda *_: self.present())
        notification.connect("close", lambda *_: app.withdraw_notification(notif_id))
        return True

    def _on_create_webview(
        self,
        _webview: WebKit.WebView,
        action: WebKit.NavigationAction,
    ) -> Optional[WebKit.WebView]:
        req = action.get_request()
        uri = req.get_uri() if req is not None else ""
        if uri:
            self._route_uri_in_app_or_browser(uri)
        return None

    def _on_decide_policy(
        self,
        _webview: WebKit.WebView,
        decision: WebKit.PolicyDecision,
        decision_type: WebKit.PolicyDecisionType,
    ) -> bool:
        if decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            nav_action = decision.get_navigation_action()
            req = nav_action.get_request() if nav_action is not None else None
            uri = req.get_uri() if req is not None else ""
            decision.ignore()
            if uri:
                self._route_uri_in_app_or_browser(uri)
            return True
        return False

    def _route_uri_in_app_or_browser(self, uri: str) -> None:
        host = _hostname_from_uri(uri)
        configured_host = self._get_configured_host()
        if host and configured_host and host == configured_host:
            self.load_url(uri)
        else:
            launcher = Gtk.UriLauncher.new(uri)
            launcher.launch(self, None, None, None)

    def _on_download_started(
        self,
        _session: WebKit.NetworkSession,
        download: WebKit.Download,
    ) -> None:
        dl_dir = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or (Path.home() / "Downloads"))
        dl_dir.mkdir(parents=True, exist_ok=True)

        def on_decide_dest(dl: WebKit.Download, suggested_filename: str) -> bool:
            dest_path = _dedupe_download_path(dl_dir, suggested_filename)
            dl.set_destination(str(dest_path))
            self.toast_overlay.add_toast(Adw.Toast(title=f"Downloading {dest_path.name}…"))
            return True

        def on_finished(dl: WebKit.Download) -> None:
            dest = dl.get_destination() or ""
            name = os.path.basename(dest) if dest else "file"
            toast = Adw.Toast(title=f"Saved {name}")
            if dest and os.path.exists(dest):
                toast.set_button_label("Open")

                def on_open(_t) -> None:
                    launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(dest))
                    launcher.launch(self, None, None, None)

                toast.connect("button-clicked", on_open)
            self.toast_overlay.add_toast(toast)

        def on_failed(_dl: WebKit.Download, err: GLib.Error) -> None:
            self.toast_overlay.add_toast(
                Adw.Toast(title=f"Download failed: {err.message if err else 'unknown error'}")
            )

        download.connect("decide-destination", on_decide_dest)
        download.connect("finished", on_finished)
        download.connect("failed", on_failed)

    def _on_web_process_terminated(
        self,
        _webview: WebKit.WebView,
        _reason: WebKit.WebProcessTerminationReason,
    ) -> None:
        if self._cleaned_up:
            return
        self.toast_overlay.add_toast(Adw.Toast(title="Web view restarted after process exit"))
        self._reload_or_retry()

    def _on_fullscreen_changed(self, *_args) -> None:
        self._is_fullscreen = self.is_fullscreen()
        self.toolbar_view.set_reveal_top_bars(not self._is_fullscreen)
        self.exit_fs_btn.set_visible(self._is_fullscreen)

    # ------------------------------------------------------------------
    # Idle / Screensaver Inhibition During Active Calls
    # ------------------------------------------------------------------
    def _on_media_state_changed(self, *_args) -> None:
        self._update_inhibit_state()

    def _is_call_or_media_active(self) -> bool:
        if not bool(self.config.get("keep_awake_in_calls", True)):
            return False
        mic_active = self.webview.get_microphone_capture_state() == WebKit.MediaCaptureState.ACTIVE
        cam_active = self.webview.get_camera_capture_state() == WebKit.MediaCaptureState.ACTIVE
        playing = bool(self.webview.get_property("is-playing-audio"))
        return mic_active or cam_active or playing

    def _update_inhibit_state(self) -> None:
        if self._cleaned_up:
            self._uninhibit_screensaver()
            return
        if self._is_call_or_media_active():
            self._inhibit_screensaver()
        else:
            self._uninhibit_screensaver()

    def _inhibit_screensaver(self) -> None:
        app = self.get_application()
        if self._inhibit_cookie == 0 and app is not None and self.get_realized():
            try:
                cookie = int(
                    app.inhibit(
                        self,
                        Gtk.ApplicationInhibitFlags.IDLE,
                        f"{self.profile.title} call active",
                    )
                )
                if cookie > 0:
                    self._inhibit_cookie = cookie
            except Exception:
                pass
        if self._ss_cookie == 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                res = bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Inhibit",
                    GLib.Variant("(susu)", (self.profile.app_id, 0, f"{self.profile.title} call active", 8)),
                    GLib.VariantType("(u)"),
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
                self._ss_cookie = int(res.unpack()[0])
            except Exception:
                self._ss_cookie = 0

    def _uninhibit_screensaver(self) -> None:
        if self._inhibit_cookie > 0:
            app = self.get_application()
            if app is not None:
                try:
                    app.uninhibit(self._inhibit_cookie)
                except Exception:
                    pass
            self._inhibit_cookie = 0
        if self._ss_cookie > 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Uninhibit",
                    GLib.Variant("(u)", (self._ss_cookie,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
            except Exception:
                pass
            self._ss_cookie = 0

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._uninhibit_screensaver()
        try:
            self.webview.stop_loading()
        except Exception:
            pass

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineCloudApp(Adw.Application):
    """Single-instance GTK4/Adwaita Application for Nextcloud or Nextcloud Talk."""

    def __init__(self, mode: str = "nextcloud") -> None:
        if mode not in PROFILES:
            raise ValueError(f"Unsupported mode: {mode}")
        self.profile = PROFILES[mode]
        super().__init__(
            application_id=self.profile.app_id,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._override_url: Optional[str] = None
        self._css_loaded = False
        self.add_main_option(
            "url",
            ord("u"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            "Open a specific URL inside the app",
            "URL",
        )
        act_present = Gio.SimpleAction.new("present", None)
        act_present.connect("activate", lambda *_: self.activate())
        self.add_action(act_present)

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

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        options = command_line.get_options_dict()
        if options.contains("url"):
            val = options.lookup_value("url", GLib.VariantType.new("s"))
            self._override_url = val.get_string() if val is not None else None
        else:
            args = command_line.get_arguments()
            if len(args) > 1 and args[1].startswith(("http://", "https://")):
                self._override_url = args[1]
        self.activate()
        return 0

    def do_activate(self) -> None:
        self._ensure_css()
        win = self.get_active_window()
        if win is None:
            win = PineCloudWindow(self, self.profile, override_url=self._override_url)
            self._override_url = None
            win.present()
        else:
            if self._override_url:
                win.load_url(self._override_url)
                self._override_url = None
            win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineCloudWindow):
            win.cleanup()
        self.quit()

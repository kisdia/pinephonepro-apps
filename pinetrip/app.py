"""Mobile-first GTK4 + Libadwaita + WebKitGTK 6.0 Trip.com app for PinePhone Pro."""

from __future__ import annotations

import os
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("WebKit", "6.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

from . import APP_ID, APP_NAME
from .config import get_cache_dir, get_data_dir, load_config, save_config

HOME_URL = "https://www.trip.com/"
DEFAULT_ZOOM = 1.0

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Mobile) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)

_BLOCKED_SCHEMES = ("ctripglobal", "trip")
_EXTERNAL_SCHEMES = ("tel", "mailto")

# Static, zero-CPU user stylesheet gently hiding common app-download prompt strips
APP_BANNER_HIDE_CSS = """
[class*="downapp"],
[id*="downapp"],
[class*="download-app-banner"],
[class*="app-download-bar"],
[data-testid*="app-download"] {
    display: none !important;
}
"""

QUICK_SECTIONS: Tuple[Tuple[str, str, str, str], ...] = (
    ("home", "Home", "go-home-symbolic", "/"),
    ("hotels", "Hotels", "mark-location-symbolic", "/hotels/"),
    ("flights", "Flights", "airplane-mode-symbolic", "/flights/"),
    ("trains", "Trains", "route-transit-symbolic", "/trains/"),
)


def is_blocked_app_deep_link(uri: str) -> bool:
    """Return True for Trip/Ctrip native app-store hijacks and deep-link redirects."""
    raw = (uri or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme in _BLOCKED_SCHEMES:
        return True
    host = (parsed.hostname or "").lower()
    if host == "tripcom.go.link" or host.endswith(".tripcom.go.link"):
        return True
    if (host == "trip.com" or host.endswith(".trip.com")) and parsed.path.startswith("/m/downapp"):
        return True
    return False


def is_external_scheme(uri: str) -> bool:
    """Return True for OS-handled communication schemes such as tel: and mailto:."""
    scheme = (urllib.parse.urlsplit((uri or "").strip()).scheme or "").lower()
    return scheme in _EXTERNAL_SCHEMES


def is_trip_origin_uri(uri: str) -> bool:
    """Return True when URI belongs to Trip.com / Ctrip domains."""
    parsed = urllib.parse.urlsplit((uri or "").strip())
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    for domain in ("trip.com", "ctrip.com"):
        if host == domain or host.endswith("." + domain):
            return True
    return False


def section_url_for_origin(current_uri: str, path: str, fallback_home: str = HOME_URL) -> str:
    """Build a section URL preserving the active regional *.trip.com host when available."""
    clean_path = "/" + (path or "/").lstrip("/")
    parsed = urllib.parse.urlsplit((current_uri or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme in ("http", "https") and (host == "trip.com" or host.endswith(".trip.com")):
        return f"https://{host}{clean_path}"

    fallback_parsed = urllib.parse.urlsplit(fallback_home)
    fb_host = (fallback_parsed.hostname or "www.trip.com").lower()
    return f"https://{fb_host}{clean_path}"


def next_unique_download_path(downloads_dir: Path, suggested_name: str) -> Path:
    """Compute a sanitized, collision-free destination path under downloads_dir."""
    base = os.path.basename((suggested_name or "").strip()) or "trip-document"
    dest = downloads_dir / base
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while dest.exists():
        dest = downloads_dir / f"{stem}_{counter}{suffix}"
        counter += 1
    return dest


class PineTripWindow(Adw.ApplicationWindow):
    """Lightweight GTK4 + Libadwaita WebKitGTK 6.0 wrapper for Trip.com."""

    def __init__(self, app: Adw.Application, initial_url: Optional[str] = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.app = app
        self.config: Dict[str, Any] = load_config()
        self._is_fullscreen = False
        self._is_loading = False
        self._section_buttons: Dict[str, Gtk.Button] = {}
        self._quick_jump_targets: Dict[str, str] = {key: path for key, _lbl, _ico, path in QUICK_SECTIONS}

        self.set_default_size(360, 680)
        self.set_resizable(True)

        self._setup_actions()
        self._build_ui()
        self.connect("notify::fullscreened", self._on_fullscreen_changed)

        target = (initial_url or "").strip() or self._initial_start_url()
        self._load_uri(target)

    def _initial_start_url(self) -> str:
        origin = str(self.config.get("last_region_origin") or "").strip()
        if origin:
            parsed = urllib.parse.urlsplit(origin)
            host = (parsed.hostname or "").lower()
            if parsed.scheme == "https" and (host == "trip.com" or host.endswith(".trip.com")):
                return f"https://{host}/"
        return str(self.config.get("home_url") or HOME_URL)

    def _setup_actions(self) -> None:
        for name, cb in (
            ("go-back", lambda *_: self.webview.go_back()),
            ("go-forward", lambda *_: self.webview.go_forward()),
            ("go-home", lambda *_: self._jump_to_section("/")),
            ("reload-stop", lambda *_: self._on_reload_or_stop()),
            ("copy-link", lambda *_: self._copy_current_link()),
            ("open-external", lambda *_: self._open_current_externally()),
            ("zoom-in", lambda *_: self._adjust_zoom(0.1)),
            ("zoom-out", lambda *_: self._adjust_zoom(-0.1)),
            ("zoom-reset", lambda *_: self._adjust_zoom(0.0)),
            ("toggle-fullscreen", lambda *_: self._toggle_fullscreen()),
            ("clear-session", lambda *_: self._confirm_clear_session()),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(self.toolbar_view)
        self.set_content(self.toast_overlay)

        # Header Bar
        self.header = Adw.HeaderBar()

        self.back_btn = Gtk.Button(
            icon_name="go-previous-symbolic",
            tooltip_text="Back",
            sensitive=False,
        )
        self.back_btn.connect("clicked", lambda *_: self.webview.go_back())
        self.header.pack_start(self.back_btn)

        home_btn = Gtk.Button(
            icon_name="go-home-symbolic",
            tooltip_text="Trip.com Home",
        )
        home_btn.connect("clicked", lambda *_: self._jump_to_section("/"))
        self.header.pack_start(home_btn)

        self.win_title = Adw.WindowTitle(title=APP_NAME, subtitle="")
        self.header.set_title_widget(self.win_title)

        self.reload_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Reload Page",
        )
        self.reload_btn.connect("clicked", lambda *_: self._on_reload_or_stop())
        self.header.pack_end(self.reload_btn)

        menu = Gio.Menu()
        sec_nav = Gio.Menu()
        sec_nav.append("Forward", "win.go-forward")
        sec_nav.append("Copy Page Link", "win.copy-link")
        sec_nav.append("Open in Browser", "win.open-external")
        menu.append_section(None, sec_nav)

        sec_view = Gio.Menu()
        sec_view.append("Zoom In", "win.zoom-in")
        sec_view.append("Zoom Out", "win.zoom-out")
        sec_view.append("Reset Zoom (100%)", "win.zoom-reset")
        sec_view.append("Fullscreen", "win.toggle-fullscreen")
        menu.append_section("View", sec_view)

        sec_sess = Gio.Menu()
        sec_sess.append("Clear Session / Log Out", "win.clear-session")
        menu.append_section("Account", sec_sess)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        self.header.pack_end(menu_btn)
        self.toolbar_view.add_top_bar(self.header)

        # Main stack: webview + error page
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.toolbar_view.set_content(self.stack)

        self._build_webview_page()
        self._build_error_page()

        # Compact Bottom Quick-Jump Bar
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, homogeneous=True)
        bottom_bar.add_css_class("pinetrip-bottom-bar")
        for key, label, icon_name, path in QUICK_SECTIONS:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("pinetrip-quick-btn")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, halign=Gtk.Align.CENTER)
            inner.append(Gtk.Image.new_from_icon_name(icon_name))
            inner.append(Gtk.Label(label=label))
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, p=path: self._jump_to_section(p))
            bottom_bar.append(btn)
            self._section_buttons[key] = btn

        self.bottom_bar = bottom_bar
        self.toolbar_view.add_bottom_bar(bottom_bar)

    def _build_webview_page(self) -> None:
        data_dir = get_data_dir()
        cache_dir = get_cache_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)

        # RK3399 4 GB memory & power tuning
        ctx = WebKit.WebContext.get_default()
        if hasattr(ctx, "set_cache_model"):
            ctx.set_cache_model(WebKit.CacheModel.DOCUMENT_VIEWER)

        self.network_session = WebKit.NetworkSession.new(str(data_dir), str(cache_dir))
        self.network_session.set_persistent_credential_storage_enabled(True)
        self.network_session.connect("download-started", self._on_download_started)

        if hasattr(WebKit, "MemoryPressureSettings"):
            mps = WebKit.MemoryPressureSettings.new()
            mps.set_memory_limit(384)
            mps.set_conservative_threshold(0.35)
            mps.set_strict_threshold(0.65)
            if hasattr(WebKit.NetworkSession, "set_memory_pressure_settings"):
                WebKit.NetworkSession.set_memory_pressure_settings(mps)

        cookie_mgr = self.network_session.get_cookie_manager()
        cookie_mgr.set_persistent_storage(
            str(data_dir / "cookies.sqlite"),
            WebKit.CookiePersistentStorage.SQLITE,
        )
        cookie_mgr.set_accept_policy(WebKit.CookieAcceptPolicy.ALWAYS)

        settings = WebKit.Settings()
        settings.set_user_agent(MOBILE_UA)
        for prop, val in (
            ("enable-javascript", True),
            ("enable-smooth-scrolling", True),
            ("enable-back-forward-navigation-gestures", True),
            ("enable-media", True),
            ("media-playback-requires-user-gesture", True),
            ("enable-webrtc", False),
            ("enable-media-stream", False),
            ("enable-page-cache", True),
        ):
            if settings.find_property(prop) is not None:
                settings.set_property(prop, val)

        if hasattr(WebKit, "HardwareAccelerationPolicy") and settings.find_property("hardware-acceleration-policy") is not None:
            on_demand = getattr(WebKit.HardwareAccelerationPolicy, "ON_DEMAND", None)
            if on_demand is not None:
                settings.set_property("hardware-acceleration-policy", on_demand)

        self.ucm = WebKit.UserContentManager()
        style_sheet = WebKit.UserStyleSheet.new(
            APP_BANNER_HIDE_CSS,
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserStyleLevel.USER,
            None,
            None,
        )
        self.ucm.add_style_sheet(style_sheet)

        self.webview = WebKit.WebView(
            network_session=self.network_session,
            settings=settings,
            user_content_manager=self.ucm,
        )
        self.webview.set_vexpand(True)
        self.webview.set_hexpand(True)

        zoom_val = float(self.config.get("zoom_level", DEFAULT_ZOOM) or DEFAULT_ZOOM)
        zoom_val = max(0.65, min(1.6, zoom_val))
        self.webview.set_zoom_level(zoom_val)

        self.webview.connect("load-changed", self._on_load_changed)
        self.webview.connect("load-failed", self._on_load_failed)
        self.webview.connect("decide-policy", self._on_decide_policy)
        self.webview.connect("create", self._on_create_webview)
        self.webview.connect("permission-request", self._on_permission_request)
        self.webview.connect("web-process-terminated", self._on_web_process_terminated)
        self.webview.connect("notify::estimated-load-progress", self._on_progress_changed)
        self.webview.connect("notify::title", self._on_title_changed)
        self.webview.connect("notify::uri", self._on_uri_changed)

        overlay = Gtk.Overlay()
        overlay.set_child(self.webview)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class("pinetrip-progress")
        self.progress_bar.set_valign(Gtk.Align.START)
        self.progress_bar.set_halign(Gtk.Align.FILL)
        self.progress_bar.set_can_target(False)
        self.progress_bar.set_visible(False)
        overlay.add_overlay(self.progress_bar)

        self.exit_fs_btn = Gtk.Button(
            icon_name="view-restore-symbolic",
            tooltip_text="Exit Fullscreen",
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
        )
        self.exit_fs_btn.add_css_class("fullscreen-exit-btn")
        self.exit_fs_btn.set_visible(False)
        self.exit_fs_btn.connect("clicked", lambda *_: self.unfullscreen())
        overlay.add_overlay(self.exit_fs_btn)

        self.stack.add_named(overlay, "webview")

    def _build_error_page(self) -> None:
        self.error_page = Adw.StatusPage(
            icon_name="network-offline-symbolic",
            title="Could Not Load Trip.com",
            description="Check your mobile data or Wi-Fi connection and try again.",
        )
        retry_btn = Gtk.Button(label="Retry", halign=Gtk.Align.CENTER)
        retry_btn.add_css_class("suggested-action")
        retry_btn.add_css_class("pill")
        retry_btn.connect("clicked", lambda *_: self._reload_or_home())
        self.error_page.set_child(retry_btn)
        self.stack.add_named(self.error_page, "error")

    # ── Navigation Helpers ──────────────────────────────────────────────

    def _load_uri(self, uri: str) -> None:
        self.stack.set_visible_child_name("webview")
        self.webview.load_uri(uri)

    def _jump_to_section(self, path: str) -> None:
        current = self.webview.get_uri() or ""
        target = section_url_for_origin(current, path, fallback_home=self._initial_start_url())
        self._load_uri(target)

    def _reload_or_home(self) -> None:
        self.stack.set_visible_child_name("webview")
        if self.webview.get_uri():
            self.webview.reload()
        else:
            self._load_uri(self._initial_start_url())

    def _on_reload_or_stop(self) -> None:
        if self._is_loading:
            self.webview.stop_loading()
        else:
            self._reload_or_home()

    def _update_nav_chrome(self) -> None:
        self.back_btn.set_sensitive(self.webview.can_go_back())
        uri = self.webview.get_uri() or ""
        path = (urllib.parse.urlsplit(uri).path or "/").lower()

        active_key = "home"
        if path.startswith("/hotels"):
            active_key = "hotels"
        elif path.startswith("/flights"):
            active_key = "flights"
        elif path.startswith("/trains"):
            active_key = "trains"

        for key, btn in self._section_buttons.items():
            if key == active_key:
                btn.add_css_class("active-section")
            else:
                btn.remove_css_class("active-section")

    def _copy_current_link(self) -> None:
        uri = self.webview.get_uri() or self._initial_start_url()
        clipboard = self.get_clipboard()
        clipboard.set(uri)
        self._show_toast("Link copied")

    def _open_current_externally(self) -> None:
        uri = self.webview.get_uri() or self._initial_start_url()
        self._open_external_uri(uri)

    def _adjust_zoom(self, delta: float) -> None:
        if delta == 0.0:
            new_zoom = DEFAULT_ZOOM
        else:
            new_zoom = max(0.65, min(1.6, round(self.webview.get_zoom_level() + delta, 2)))
        self.webview.set_zoom_level(new_zoom)
        self.config["zoom_level"] = new_zoom
        save_config(self.config)
        self._show_toast(f"Zoom {int(round(new_zoom * 100))}%")

    def _toggle_fullscreen(self) -> None:
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self.fullscreen()

    def _on_fullscreen_changed(self, _win: Gtk.Window, _pspec: object) -> None:
        self._is_fullscreen = self.is_fullscreen()
        self.toolbar_view.set_reveal_top_bars(not self._is_fullscreen)
        self.toolbar_view.set_reveal_bottom_bars(not self._is_fullscreen)
        self.exit_fs_btn.set_visible(self._is_fullscreen)

    # ── WebView Signal Handlers ─────────────────────────────────────────

    def _on_load_changed(self, _wv: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event == WebKit.LoadEvent.STARTED:
            self._is_loading = True
            self.reload_btn.set_icon_name("process-stop-symbolic")
            self.reload_btn.set_tooltip_text("Stop Loading")
        elif event == WebKit.LoadEvent.FINISHED:
            self._is_loading = False
            self.reload_btn.set_icon_name("view-refresh-symbolic")
            self.reload_btn.set_tooltip_text("Reload Page")
            self.progress_bar.set_visible(False)
        self._update_nav_chrome()

    def _on_progress_changed(self, wv: WebKit.WebView, _pspec: object) -> None:
        prog = wv.get_estimated_load_progress()
        if 0.0 < prog < 1.0:
            self.progress_bar.set_fraction(prog)
            self.progress_bar.set_visible(True)
        else:
            self.progress_bar.set_visible(False)

    def _on_title_changed(self, wv: WebKit.WebView, _pspec: object) -> None:
        title = (wv.get_title() or "").strip()
        if title and title.lower() != "trip.com":
            self.win_title.set_subtitle(title)
        else:
            self.win_title.set_subtitle("")

    def _on_uri_changed(self, wv: WebKit.WebView, _pspec: object) -> None:
        uri = wv.get_uri() or ""
        self._update_nav_chrome()
        parsed = urllib.parse.urlsplit(uri)
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "https" and (host == "trip.com" or host.endswith(".trip.com")):
            origin = f"https://{host}"
            if origin != self.config.get("last_region_origin"):
                self.config["last_region_origin"] = origin
                save_config(self.config)

    def _on_load_failed(
        self,
        _wv: WebKit.WebView,
        _event: WebKit.LoadEvent,
        _uri: str,
        error: GLib.Error,
    ) -> bool:
        self._is_loading = False
        self.reload_btn.set_icon_name("view-refresh-symbolic")
        self.progress_bar.set_visible(False)
        # Ignore cancelled loads during rapid redirects/navigation
        if error and error.code == 302:
            return True
        self.error_page.set_description(error.message if error else "Network error loading Trip.com.")
        self.stack.set_visible_child_name("error")
        return True

    def _on_web_process_terminated(
        self,
        _wv: WebKit.WebView,
        reason: WebKit.WebProcessTerminationReason,
    ) -> None:
        self.error_page.set_description(f"Web process stopped ({reason.value_nick}). Tap Retry to reload.")
        self.stack.set_visible_child_name("error")

    def _on_decide_policy(
        self,
        _wv: WebKit.WebView,
        decision: WebKit.PolicyDecision,
        decision_type: WebKit.PolicyDecisionType,
    ) -> bool:
        if decision_type not in (
            WebKit.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit.PolicyDecisionType.NEW_WINDOW_ACTION,
        ):
            return False

        nav_action = decision.get_navigation_action()
        req = nav_action.get_request()
        uri = req.get_uri() if req else ""
        if not uri:
            return False

        if is_blocked_app_deep_link(uri):
            decision.ignore()
            self._show_toast("Stayed in PineTrip web view")
            return True

        if is_external_scheme(uri):
            decision.ignore()
            self._open_external_uri(uri)
            return True

        if decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            if is_trip_origin_uri(uri):
                self._load_uri(uri)
            else:
                self._open_external_uri(uri)
            return True

        return False

    def _on_create_webview(
        self,
        _wv: WebKit.WebView,
        nav_action: WebKit.NavigationAction,
    ) -> Optional[WebKit.WebView]:
        req = nav_action.get_request()
        uri = req.get_uri() if req else ""
        if uri:
            if is_blocked_app_deep_link(uri):
                self._show_toast("Stayed in PineTrip web view")
            elif is_trip_origin_uri(uri):
                self._load_uri(uri)
            elif uri.startswith(("http://", "https://")) or is_external_scheme(uri):
                self._open_external_uri(uri)
        return None

    def _open_external_uri(self, uri: str) -> None:
        launcher = Gtk.UriLauncher.new(uri)
        launcher.launch(self, None, None)

    def _on_permission_request(self, _wv: WebKit.WebView, request: WebKit.PermissionRequest) -> bool:
        if isinstance(request, WebKit.NotificationPermissionRequest):
            request.allow()
            return True

        if isinstance(request, WebKit.GeolocationPermissionRequest):
            if bool(self.config.get("allow_geolocation", False)):
                request.allow()
                return True

            dlg = Adw.AlertDialog(
                heading="Allow Location Access?",
                body="Trip.com is requesting your location to find nearby hotels and airports.",
            )
            dlg.add_response("deny", "Deny")
            dlg.add_response("once", "Allow Once")
            dlg.add_response("always", "Always Allow")
            dlg.set_default_response("once")
            dlg.set_close_response("deny")

            def on_resp(d: Adw.AlertDialog, res: Gio.AsyncResult) -> None:
                choice = d.choose_finish(res)
                if choice == "always":
                    self.config["allow_geolocation"] = True
                    save_config(self.config)
                    request.allow()
                elif choice == "once":
                    request.allow()
                else:
                    request.deny()

            dlg.choose(self, None, on_resp)
            return True

        if isinstance(request, WebKit.UserMediaPermissionRequest):
            request.deny()
            return True

        return False

    def _on_download_started(self, _sess: WebKit.NetworkSession, download: WebKit.Download) -> None:
        downloads = Path.home() / "Downloads"
        downloads.mkdir(parents=True, exist_ok=True)

        def on_decide_dest(dl: WebKit.Download, suggested: str) -> bool:
            dest = next_unique_download_path(downloads, suggested or "trip-itinerary")
            dl.set_destination(dest.as_uri())
            return True

        def on_finished(dl: WebKit.Download) -> None:
            dest_uri = dl.get_destination() or ""
            fname = os.path.basename(urllib.parse.urlsplit(dest_uri).path) or "file"
            toast = Adw.Toast(title=f"Saved Downloads/{fname}")
            if dest_uri:
                toast.set_button_label("Open")
                toast.connect("button-clicked", lambda *_a, u=dest_uri: self._open_external_uri(u))
            self.toast_overlay.add_toast(toast)

        download.connect("decide-destination", on_decide_dest)
        download.connect("finished", on_finished)

    def _confirm_clear_session(self) -> None:
        dlg = Adw.AlertDialog(
            heading="Clear Trip.com Session?",
            body="This signs you out on this PinePhone and clears cached Trip.com cookies and data.",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clear", "Log Out")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def on_resp(d: Adw.AlertDialog, res: Gio.AsyncResult) -> None:
            if d.choose_finish(res) == "clear":
                self.config["last_region_origin"] = ""
                save_config(self.config)
                wdm = self.network_session.get_website_data_manager()
                wdm.clear(
                    WebKit.WebsiteDataTypes.ALL,
                    0,
                    None,
                    lambda *_a: self._load_uri(HOME_URL),
                )
                self._show_toast("Session cleared")

        dlg.choose(self, None, on_resp)

    def _show_toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=message))


class PineTripApp(Adw.Application):
    """Libadwaita application wrapper for PineTrip."""

    def __init__(self, flags: Gio.ApplicationFlags = Gio.ApplicationFlags.HANDLES_OPEN) -> None:
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: Optional[PineTripWindow] = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.DEFAULT)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).parent / "style.css"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = PineTripWindow(self)
        self.window.present()

    def do_open(self, files: List[Gio.File], _n_files: int, _hint: str) -> None:
        uri = files[0].get_uri() if files else None
        if self.window is None:
            self.window = PineTripWindow(self, initial_url=uri)
        elif uri:
            self.window._load_uri(uri)
        self.window.present()

    def quit_cleanly(self) -> None:
        if self.window is not None:
            self.window.close()
        self.quit()

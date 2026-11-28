"""Main GTK4 + Libadwaita + WebKitGTK 6.0 window for PineWhatsApp."""

from __future__ import annotations

import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

from .config import get_cache_dir, get_data_dir, load_config, save_config

APP_ID = "org.pinephone.PineWhatsApp"
WHATSAPP_URL = "https://web.whatsapp.com/"
DEFAULT_ZOOM = 0.85
DESKTOP_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)

_UNREAD_TITLE_RE = re.compile(r"^\((\d+)\)\s*")

_IN_APP_DOMAINS = (
    "web.whatsapp.com",
    "whatsapp.com",
    "whatsapp.net",
)

# Mobile-fit CSS adapts desktop WhatsApp Web panes cleanly onto 360px PinePhone screens
# without breaking the QR / link-with-phone-number onboarding view.
MOBILE_FIT_CSS = """
html.pinewa-mobile,
html.pinewa-mobile body,
html.pinewa-mobile #app,
html.pinewa-mobile [data-testid="landing-wrapper"],
html.pinewa-mobile .landing-wrapper,
html.pinewa-mobile .landing-window {
    min-width: 0 !important;
    max-width: 100vw !important;
    width: 100% !important;
    overflow-x: hidden !important;
}

html.pinewa-mobile body:has(#side):has(#main) .two,
html.pinewa-mobile body:has(#side):has(#main) .three {
    min-width: 0 !important;
    max-width: 100vw !important;
    width: 100vw !important;
}

html.pinewa-mobile:not(.pinewa-show-chat) body:has(#side):has(#main) #side {
    flex: 1 0 100vw !important;
    width: 100vw !important;
    max-width: 100vw !important;
    min-width: 100vw !important;
}

html.pinewa-mobile:not(.pinewa-show-chat) body:has(#side):has(#main) #main {
    display: none !important;
}

html.pinewa-mobile.pinewa-show-chat body:has(#side):has(#main) #side {
    display: none !important;
}

html.pinewa-mobile.pinewa-show-chat body:has(#side):has(#main) #main {
    flex: 1 0 100vw !important;
    width: 100vw !important;
    max-width: 100vw !important;
    min-width: 100vw !important;
}
"""

MOBILE_FIT_JS = """
(() => {
    if (window.__pinewaInstalled) return;
    window.__pinewaInstalled = true;

    window.__pinewaSetMobile = (enabled) => {
        document.documentElement.classList.toggle('pinewa-mobile', !!enabled);
    };

    window.__pinewaShowList = () => {
        document.documentElement.classList.remove('pinewa-show-chat');
    };

    window.__pinewaShowChat = () => {
        document.documentElement.classList.add('pinewa-show-chat');
    };

    document.addEventListener('click', (ev) => {
        const side = document.getElementById('side');
        if (!side || !side.contains(ev.target)) return;
        const row = ev.target.closest('[role="listitem"], [role="row"], [data-testid="cell-frame-container"]');
        if (row) {
            setTimeout(() => document.documentElement.classList.add('pinewa-show-chat'), 30);
        }
    }, true);
})();
"""


def _is_in_app_uri(uri: str) -> bool:
    if not uri or uri.startswith(("about:", "blob:", "data:")):
        return True
    parsed = urllib.parse.urlsplit(uri)
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    return any(host == dom or host.endswith("." + dom) for dom in _IN_APP_DOMAINS)


class PineWhatsAppWindow(Adw.ApplicationWindow):
    """Lightweight GTK4 + Libadwaita WebKitGTK 6.0 wrapper for WhatsApp Web."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="WhatsApp")
        self.set_default_size(360, 680)
        self.app = app
        self.config: Dict[str, Any] = load_config()
        self._is_fullscreen = False
        self._style_sheet: Optional[WebKit.UserStyleSheet] = None

        self._setup_actions()
        self._build_ui()
        self._load_whatsapp()

    def _setup_actions(self) -> None:
        act_back = Gio.SimpleAction.new("show-chats", None)
        act_back.connect("activate", lambda *_: self._show_chat_list())
        self.add_action(act_back)

        act_reload = Gio.SimpleAction.new("reload", None)
        act_reload.connect("activate", lambda *_: self._reload_page())
        self.add_action(act_reload)

        mobile_state = GLib.Variant.new_boolean(bool(self.config.get("mobile_fit", True)))
        act_mobile = Gio.SimpleAction.new_stateful("toggle-mobile-fit", None, mobile_state)
        act_mobile.connect("activate", self._on_toggle_mobile_fit)
        self.add_action(act_mobile)

        for name, delta in (("zoom-in", 0.05), ("zoom-out", -0.05), ("zoom-reset", 0.0)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", self._on_zoom_action, delta)
            self.add_action(act)

        act_fs = Gio.SimpleAction.new("toggle-fullscreen", None)
        act_fs.connect(
            "activate",
            lambda *_: self.unfullscreen() if self._is_fullscreen else self.fullscreen(),
        )
        self.add_action(act_fs)

        act_clear = Gio.SimpleAction.new("clear-session", None)
        act_clear.connect("activate", lambda *_: self._confirm_clear_session())
        self.add_action(act_clear)

        self.connect("notify::fullscreened", self._on_fullscreen_changed)

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(self.toolbar_view)

        self.header = Adw.HeaderBar()
        self.back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.back_btn.set_tooltip_text("Back to Chats")
        self.back_btn.connect("clicked", lambda *_: self._show_chat_list())
        self.header.pack_start(self.back_btn)

        reload_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        reload_btn.set_tooltip_text("Reload WhatsApp")
        reload_btn.connect("clicked", lambda *_: self._reload_page())
        self.header.pack_start(reload_btn)

        self.win_title = Adw.WindowTitle(title="WhatsApp", subtitle="")
        self.header.set_title_widget(self.win_title)

        menu = Gio.Menu()
        sec_nav = Gio.Menu()
        sec_nav.append("Mobile Fit Layout", "win.toggle-mobile-fit")
        sec_nav.append("Reload", "win.reload")
        sec_nav.append("Fullscreen", "win.toggle-fullscreen")
        menu.append_section(None, sec_nav)

        sec_zoom = Gio.Menu()
        sec_zoom.append("Zoom In", "win.zoom-in")
        sec_zoom.append("Zoom Out", "win.zoom-out")
        sec_zoom.append("Reset Zoom (85%)", "win.zoom-reset")
        menu.append_section("View", sec_zoom)

        sec_sess = Gio.Menu()
        sec_sess.append("Clear Session / Log Out", "win.clear-session")
        menu.append_section("Account", sec_sess)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        self.header.pack_end(menu_btn)
        self.toolbar_view.add_top_bar(self.header)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.toolbar_view.set_content(self.stack)

        self._build_webview_page()
        self._build_error_page()

    def _build_webview_page(self) -> None:
        data_dir = get_data_dir()
        cache_dir = get_cache_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)

        self.network_session = WebKit.NetworkSession.new(str(data_dir), str(cache_dir))
        self.network_session.set_persistent_credential_storage_enabled(True)
        self.network_session.connect("download-started", self._on_download_started)

        cookie_mgr = self.network_session.get_cookie_manager()
        cookie_mgr.set_persistent_storage(
            str(data_dir / "cookies.sqlite"),
            WebKit.CookiePersistentStorage.SQLITE,
        )
        cookie_mgr.set_accept_policy(WebKit.CookieAcceptPolicy.ALWAYS)

        settings = WebKit.Settings()
        settings.set_user_agent(DESKTOP_UA)
        for prop, val in (
            ("enable-javascript", True),
            ("enable-media", True),
            ("enable-media-stream", True),
            ("enable-webrtc", True),
            ("enable-mediasource", True),
            ("enable-smooth-scrolling", True),
            ("media-playback-requires-user-gesture", False),
            ("hardware-acceleration-policy", WebKit.HardwareAccelerationPolicy.ALWAYS),
        ):
            if settings.find_property(prop) is not None:
                settings.set_property(prop, val)

        self.ucm = WebKit.UserContentManager()
        self._style_sheet = WebKit.UserStyleSheet.new(
            MOBILE_FIT_CSS,
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserStyleLevel.USER,
            None,
            None,
        )
        self.ucm.add_style_sheet(self._style_sheet)
        script = WebKit.UserScript.new(
            MOBILE_FIT_JS,
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserScriptInjectionTime.END,
            None,
            None,
        )
        self.ucm.add_script(script)

        self.webview = WebKit.WebView(
            network_session=self.network_session,
            settings=settings,
            user_content_manager=self.ucm,
        )
        self.webview.set_vexpand(True)
        self.webview.set_hexpand(True)

        zoom_val = float(self.config.get("zoom_level", DEFAULT_ZOOM) or DEFAULT_ZOOM)
        self.webview.set_zoom_level(max(0.55, min(1.6, zoom_val)))

        self.webview.connect("load-changed", self._on_load_changed)
        self.webview.connect("load-failed", self._on_load_failed)
        self.webview.connect("permission-request", self._on_permission_request)
        self.webview.connect("show-notification", self._on_show_notification)
        self.webview.connect("decide-policy", self._on_decide_policy)
        self.webview.connect("create", self._on_create_webview)
        self.webview.connect("web-process-terminated", self._on_web_process_terminated)
        self.webview.connect("notify::estimated-load-progress", self._on_progress_changed)
        self.webview.connect("notify::title", self._on_title_changed)

        overlay = Gtk.Overlay()
        overlay.set_child(self.webview)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class("pinewa-progress")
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
        self.error_page = Adw.StatusPage(
            icon_name="network-error-symbolic",
            title="Could Not Load WhatsApp",
            description="Check your mobile data or Wi-Fi connection and try again.",
        )
        retry_btn = Gtk.Button(label="Retry", halign=Gtk.Align.CENTER)
        retry_btn.add_css_class("suggested-action")
        retry_btn.add_css_class("pill")
        retry_btn.connect("clicked", lambda *_: self._reload_page())
        self.error_page.set_child(retry_btn)
        self.stack.add_named(self.error_page, "error")

    # ── Navigation & Layout Helpers ─────────────────────────────────────

    def _load_whatsapp(self) -> None:
        self.stack.set_visible_child_name("webview")
        self.webview.load_uri(WHATSAPP_URL)

    def _reload_page(self) -> None:
        self.stack.set_visible_child_name("webview")
        if self.webview.get_uri():
            self.webview.reload()
        else:
            self.webview.load_uri(WHATSAPP_URL)

    def _apply_mobile_fit_js(self) -> None:
        enabled = bool(self.config.get("mobile_fit", True))
        js = f"window.__pinewaSetMobile && window.__pinewaSetMobile({'true' if enabled else 'false'});"
        self.webview.evaluate_javascript(js, -1, None, None, None, None)

    def _show_chat_list(self) -> None:
        self.webview.evaluate_javascript(
            "window.__pinewaShowList && window.__pinewaShowList();",
            -1,
            None,
            None,
            None,
            None,
        )

    def _on_toggle_mobile_fit(self, action: Gio.SimpleAction, _param: object) -> None:
        new_val = not bool(action.get_state().get_boolean())
        action.set_state(GLib.Variant.new_boolean(new_val))
        self.config["mobile_fit"] = new_val
        save_config(self.config)
        self._apply_mobile_fit_js()
        self._show_toast("Mobile Fit enabled" if new_val else "Desktop layout enabled")

    def _on_zoom_action(self, _act: Gio.SimpleAction, _param: object, delta: float) -> None:
        if delta == 0.0:
            new_zoom = DEFAULT_ZOOM
        else:
            new_zoom = max(0.55, min(1.6, round(self.webview.get_zoom_level() + delta, 2)))
        self.webview.set_zoom_level(new_zoom)
        self.config["zoom_level"] = new_zoom
        save_config(self.config)
        self._show_toast(f"Zoom {int(round(new_zoom * 100))}%")

    def _on_fullscreen_changed(self, _win: Gtk.Window, _pspec: object) -> None:
        self._is_fullscreen = self.is_fullscreen()
        self.toolbar_view.set_reveal_top_bars(not self._is_fullscreen)
        self.exit_fs_btn.set_visible(self._is_fullscreen)

    # ── WebView Signals ─────────────────────────────────────────────────

    def _on_load_changed(self, _wv: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self.progress_bar.set_visible(False)
            self._apply_mobile_fit_js()

    def _on_progress_changed(self, wv: WebKit.WebView, _pspec: object) -> None:
        prog = wv.get_estimated_load_progress()
        if 0.0 < prog < 1.0:
            self.progress_bar.set_fraction(prog)
            self.progress_bar.set_visible(True)
        else:
            self.progress_bar.set_visible(False)

    def _on_title_changed(self, wv: WebKit.WebView, _pspec: object) -> None:
        title = (wv.get_title() or "").strip()
        m = _UNREAD_TITLE_RE.match(title)
        if m:
            self.win_title.set_subtitle(f"{m.group(1)} unread")
        else:
            self.win_title.set_subtitle("")

    def _on_load_failed(
        self,
        _wv: WebKit.WebView,
        _event: WebKit.LoadEvent,
        _uri: str,
        error: GLib.Error,
    ) -> bool:
        # Ignore cancelled navigations when switching URIs
        if error and error.code == 302:
            return True
        self.error_page.set_description(error.message if error else "Network error loading WhatsApp Web.")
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
        if uri and not _is_in_app_uri(uri):
            decision.ignore()
            self._open_external_uri(uri)
            return True
        return False

    def _on_create_webview(self, _wv: WebKit.WebView, nav_action: WebKit.NavigationAction) -> Optional[WebKit.WebView]:
        req = nav_action.get_request()
        uri = req.get_uri() if req else ""
        if uri and uri.startswith(("http://", "https://")):
            self._open_external_uri(uri)
        return None

    def _open_external_uri(self, uri: str) -> None:
        launcher = Gtk.UriLauncher.new(uri)
        launcher.launch(self, None, None)

    def _on_permission_request(self, _wv: WebKit.WebView, request: WebKit.PermissionRequest) -> bool:
        if isinstance(request, (WebKit.NotificationPermissionRequest, WebKit.DeviceInfoPermissionRequest)):
            request.allow()
            return True

        if isinstance(request, WebKit.UserMediaPermissionRequest):
            need_mic = request.is_for_audio_device()
            need_cam = request.is_for_video_device()
            mic_ok = not need_mic or bool(self.config.get("allow_microphone", False))
            cam_ok = not need_cam or bool(self.config.get("allow_camera", False))
            if mic_ok and cam_ok:
                request.allow()
                return True

            parts = []
            if need_mic:
                parts.append("microphone")
            if need_cam:
                parts.append("camera")
            label = " and ".join(parts) or "media devices"

            dlg = Adw.AlertDialog(
                heading="Allow Media Access?",
                body=f"WhatsApp Web is requesting access to your {label}.",
            )
            dlg.add_response("deny", "Deny")
            dlg.add_response("once", "Allow Once")
            dlg.add_response("always", "Always Allow")
            dlg.set_default_response("once")
            dlg.set_close_response("deny")

            def on_resp(d: Adw.AlertDialog, res: Gio.AsyncResult) -> None:
                choice = d.choose_finish(res)
                if choice == "always":
                    if need_mic:
                        self.config["allow_microphone"] = True
                    if need_cam:
                        self.config["allow_camera"] = True
                    save_config(self.config)
                    request.allow()
                elif choice == "once":
                    request.allow()
                else:
                    request.deny()

            dlg.choose(self, None, on_resp)
            return True

        return False

    def _on_show_notification(self, _wv: WebKit.WebView, notif: WebKit.Notification) -> bool:
        g_notif = Gio.Notification.new(notif.get_title() or "WhatsApp")
        body = notif.get_body()
        if body:
            g_notif.set_body(body)
        self.app.send_notification(f"wa-{notif.get_id()}", g_notif)
        return True

    def _on_download_started(self, _sess: WebKit.NetworkSession, download: WebKit.Download) -> None:
        downloads = Path.home() / "Downloads"
        downloads.mkdir(parents=True, exist_ok=True)

        def on_decide_dest(dl: WebKit.Download, suggested: str) -> bool:
            safe_name = os.path.basename(suggested or "whatsapp-file")
            dest = downloads / safe_name
            stem, suffix = dest.stem, dest.suffix
            counter = 1
            while dest.exists():
                dest = downloads / f"{stem}_{counter}{suffix}"
                counter += 1
            dl.set_destination(dest.as_uri())
            return True

        download.connect("decide-destination", on_decide_dest)
        download.connect(
            "finished",
            lambda dl: self._show_toast(
                f"Saved to Downloads/{os.path.basename(urllib.parse.urlsplit(dl.get_destination()).path)}"
            ),
        )

    def _confirm_clear_session(self) -> None:
        dlg = Adw.AlertDialog(
            heading="Clear WhatsApp Session?",
            body="This signs you out on this PinePhone and clears cached WhatsApp Web data.",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clear", "Log Out")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def on_resp(d: Adw.AlertDialog, res: Gio.AsyncResult) -> None:
            if d.choose_finish(res) == "clear":
                wdm = self.network_session.get_website_data_manager()
                wdm.clear(
                    WebKit.WebsiteDataTypes.ALL,
                    0,
                    None,
                    lambda *_a: self._load_whatsapp(),
                )
                self._show_toast("Session cleared")

        dlg.choose(self, None, on_resp)

    def _show_toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=message))


class PineWhatsAppApp(Adw.Application):
    """Libadwaita application wrapper for PineWhatsApp."""

    def __init__(self, flags: Gio.ApplicationFlags = Gio.ApplicationFlags.FLAGS_NONE) -> None:
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: Optional[PineWhatsAppWindow] = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).parent / "style.css"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = PineWhatsAppWindow(self)
        self.window.present()

    def quit_cleanly(self) -> None:
        if self.window is not None:
            self.window.close()
        self.quit()

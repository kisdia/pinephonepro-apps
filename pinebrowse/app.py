"""Main GTK4 + Libadwaita + WebKitGTK 6.0 window for PineBrowse (max 5 tabs)."""

from __future__ import annotations

import html
import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, WebKit  # noqa: E402

from .adblock import load_or_compile_filter
from .config import get_cache_dir, get_data_dir, load_config, save_config

APP_ID = "org.pinephone.PineBrowse"
MAX_TABS = 5
HOME_URI = "pinebrowse://home"
DEFAULT_ZOOM = 1.0

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Mobile) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Mobile Safari/537.36"
)
DESKTOP_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)


@dataclass
class BrowserTab:
    """State wrapper for a single PineBrowse WebView tab."""

    tab_id: int
    webview: WebKit.WebView
    title: str = "New Tab"
    uri: str = HOME_URI
    is_loading: bool = False
    progress: float = 0.0


def normalize_input_to_url(raw: str) -> str:
    """Turn a user address-bar input into a navigable URL or DuckDuckGo search URL."""
    text = (raw or "").strip()
    if not text:
        return HOME_URI
    if text == HOME_URI:
        return HOME_URI

    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme in ("http", "https", "about", "file"):
        return text

    # Treat single-token strings with dots or localhost[:port] as hostnames
    if " " not in text and ("." in text or text.startswith("localhost")):
        return f"https://{text}"

    return f"https://duckduckgo.com/?q={urllib.parse.quote_plus(text)}"


def _build_home_html(bookmarks: List[Dict[str, str]], tab_count: int) -> str:
    cards = []
    for bm in bookmarks[:12]:
        t = html.escape(bm.get("title") or bm.get("url") or "Bookmark")
        u = html.escape(bm.get("url") or "")
        host = html.escape(urllib.parse.urlsplit(bm.get("url", "")).netloc or u)
        cards.append(
            f'<a class="card" href="{u}">'
            f'<div class="card-title">{t}</div>'
            f'<div class="card-url">{host}</div>'
            f"</a>"
        )
    grid = "".join(cards) or '<p class="muted">No bookmarks yet.</p>'
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>New Tab</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{
    margin: 0; padding: 20px 14px 32px;
    font-family: system-ui, -apple-system, sans-serif;
    background: #16181d; color: #eceff4;
  }}
  .hero {{ text-align: center; margin: 12px 0 18px; }}
  .hero h1 {{ margin: 0 0 4px; font-size: 1.35rem; }}
  .muted {{ color: #9aa4b2; font-size: 0.85rem; margin: 0; }}
  form {{ display: flex; gap: 8px; margin: 0 0 20px; }}
  input {{
    flex: 1; padding: 11px 13px; border-radius: 99px; border: 1px solid #303642;
    background: #22262e; color: #ffffff; font-size: 0.95rem;
  }}
  button {{
    padding: 0 16px; border-radius: 99px; border: none;
    background: #3584e4; color: #fff; font-weight: 600; font-size: 0.9rem;
  }}
  .grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px;
  }}
  .card {{
    display: block; text-decoration: none; color: inherit;
    background: #21252d; border: 1px solid #2d333f; border-radius: 12px;
    padding: 12px;
  }}
  .card-title {{ font-weight: 600; font-size: 0.92rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .card-url {{ color: #8b95a5; font-size: 0.76rem; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
</style>
</head>
<body>
  <div class="hero">
    <h1>PineBrowse</h1>
    <p class="muted">Lightweight WebKit · Ad-Block Active · {tab_count}/{MAX_TABS} Tabs</p>
  </div>
  <form action="https://duckduckgo.com/" method="get">
    <input type="search" name="q" placeholder="Search DuckDuckGo or enter URL above..." autocomplete="off">
    <button type="submit">Go</button>
  </form>
  <div class="grid">{grid}</div>
</body>
</html>"""


class PineBrowseWindow(Adw.ApplicationWindow):
    """Lightweight, 5-tab capped mobile browser window."""

    def __init__(self, app: Adw.Application, initial_url: Optional[str] = None) -> None:
        super().__init__(application=app, title="PineBrowse")
        self.set_default_size(360, 680)
        self.app = app
        self.config: Dict[str, Any] = load_config()
        self.tabs: List[BrowserTab] = []
        self.active_tab_id: Optional[int] = None
        self._next_tab_id = 1
        self._adblock_filter: Optional[WebKit.UserContentFilter] = None
        self._entry_syncing = False

        self._init_webkit_shared()
        self._setup_actions()
        self._build_ui()

        target = normalize_input_to_url(initial_url) if initial_url else HOME_URI
        self.open_new_tab(target)

    def _init_webkit_shared(self) -> None:
        data_dir = get_data_dir()
        cache_dir = get_cache_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)

        # Conservative cache model + optional MemoryPressureSettings to limit 4 GB RAM growth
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
        cookie_mgr.set_accept_policy(WebKit.CookieAcceptPolicy.NO_THIRD_PARTY)

        self.settings = WebKit.Settings()
        self.settings.set_user_agent(
            DESKTOP_UA if self.config.get("desktop_mode") else MOBILE_UA
        )
        for prop, val in (
            ("enable-javascript", True),
            ("enable-smooth-scrolling", True),
            ("enable-back-forward-navigation-gestures", True),
            ("enable-media", True),
            ("enable-mediasource", True),
            ("media-playback-requires-user-gesture", True),
            ("enable-page-cache", True),
            ("hardware-acceleration-policy", WebKit.HardwareAccelerationPolicy.ALWAYS),
        ):
            if self.settings.find_property(prop) is not None:
                self.settings.set_property(prop, val)

        self.ucm = WebKit.UserContentManager()
        load_or_compile_filter(data_dir / "adblock-store", self._on_adblock_ready)

    def _on_adblock_ready(self, flt: Optional[WebKit.UserContentFilter]) -> None:
        self._adblock_filter = flt
        if flt is not None and self.config.get("adblock_enabled", True):
            self.ucm.add_filter(flt)

    def _setup_actions(self) -> None:
        act_new = Gio.SimpleAction.new("new-tab", None)
        act_new.connect("activate", lambda *_: self.open_new_tab(HOME_URI))
        self.add_action(act_new)

        act_close = Gio.SimpleAction.new("close-tab", None)
        act_close.connect("activate", lambda *_: self.close_tab(self.active_tab_id))
        self.add_action(act_close)

        act_fwd = Gio.SimpleAction.new("go-forward", None)
        act_fwd.connect("activate", lambda *_: self._go_forward())
        self.add_action(act_fwd)

        act_find = Gio.SimpleAction.new("find-in-page", None)
        act_find.connect("activate", lambda *_: self.find_bar.set_search_mode(not self.find_bar.get_search_mode()))
        self.add_action(act_find)

        act_bm = Gio.SimpleAction.new("bookmarks", None)
        act_bm.connect("activate", lambda *_: self._open_bookmarks_dialog())
        self.add_action(act_bm)

        act_add_bm = Gio.SimpleAction.new("add-bookmark", None)
        act_add_bm.connect("activate", lambda *_: self._bookmark_current_page())
        self.add_action(act_add_bm)

        ad_state = GLib.Variant.new_boolean(bool(self.config.get("adblock_enabled", True)))
        act_ad = Gio.SimpleAction.new_stateful("toggle-adblock", None, ad_state)
        act_ad.connect("activate", self._on_toggle_adblock)
        self.add_action(act_ad)

        desk_state = GLib.Variant.new_boolean(bool(self.config.get("desktop_mode", False)))
        act_desk = Gio.SimpleAction.new_stateful("toggle-desktop", None, desk_state)
        act_desk.connect("activate", self._on_toggle_desktop)
        self.add_action(act_desk)

        for name, delta in (("zoom-in", 0.1), ("zoom-out", -0.1), ("zoom-reset", 0.0)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", self._on_zoom_action, delta)
            self.add_action(act)

        act_clear = Gio.SimpleAction.new("clear-data", None)
        act_clear.connect("activate", lambda *_: self._confirm_clear_data())
        self.add_action(act_clear)

        self.app.set_accels_for_action("win.new-tab", ["<Control>t"])
        self.app.set_accels_for_action("win.close-tab", ["<Control>w"])
        self.app.set_accels_for_action("win.find-in-page", ["<Control>f"])

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        header = Adw.HeaderBar()
        header.set_show_title(False)

        self.back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.back_btn.set_tooltip_text("Back")
        self.back_btn.connect("clicked", lambda *_: self._go_back())
        header.pack_start(self.back_btn)

        self.reload_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.reload_btn.set_tooltip_text("Reload / Stop")
        self.reload_btn.connect("clicked", lambda *_: self._reload_or_stop())
        header.pack_start(self.reload_btn)

        self.url_entry = Gtk.Entry()
        self.url_entry.set_placeholder_text("Search or enter URL")
        self.url_entry.set_hexpand(True)
        self.url_entry.set_input_purpose(Gtk.InputPurpose.URL)
        self.url_entry.add_css_class("pinebrowse-url-entry")
        self.url_entry.connect("activate", self._on_url_activate)
        header.set_title_widget(self.url_entry)

        self.tab_btn = Gtk.Button(label=f"1/{MAX_TABS}")
        self.tab_btn.add_css_class("pinebrowse-tab-pill")
        self.tab_btn.set_tooltip_text(f"Tabs (max {MAX_TABS})")
        self.tab_btn.connect("clicked", lambda *_: self._open_tabs_dialog())
        header.pack_end(self.tab_btn)

        menu = Gio.Menu()
        sec_nav = Gio.Menu()
        sec_nav.append("New Tab (max 5)", "win.new-tab")
        sec_nav.append("Forward", "win.go-forward")
        sec_nav.append("Find in Page", "win.find-in-page")
        menu.append_section(None, sec_nav)

        sec_bm = Gio.Menu()
        sec_bm.append("Bookmarks", "win.bookmarks")
        sec_bm.append("Bookmark This Page", "win.add-bookmark")
        menu.append_section(None, sec_bm)

        sec_perf = Gio.Menu()
        sec_perf.append("Ad & Tracker Blocker", "win.toggle-adblock")
        sec_perf.append("Desktop Site", "win.toggle-desktop")
        sec_perf.append("Zoom In", "win.zoom-in")
        sec_perf.append("Zoom Out", "win.zoom-out")
        sec_perf.append("Reset Zoom", "win.zoom-reset")
        menu.append_section("Performance & View", sec_perf)

        sec_priv = Gio.Menu()
        sec_priv.append("Clear Cache & Cookies", "win.clear-data")
        menu.append_section(None, sec_priv)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        header.pack_end(menu_btn)
        toolbar_view.add_top_bar(header)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.find_bar = Gtk.SearchBar()
        self.find_entry = Gtk.SearchEntry(placeholder_text="Find in page...")
        self.find_entry.set_hexpand(True)
        self.find_entry.connect("search-changed", self._on_find_changed)
        self.find_entry.connect("activate", lambda *_: self._find_next())
        self.find_bar.set_child(self.find_entry)
        self.find_bar.connect_entry(self.find_entry)
        content_box.append(self.find_bar)

        overlay = Gtk.Overlay()
        overlay.set_vexpand(True)

        self.tab_stack = Gtk.Stack()
        self.tab_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        overlay.set_child(self.tab_stack)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class("pinebrowse-progress")
        self.progress_bar.set_valign(Gtk.Align.START)
        self.progress_bar.set_halign(Gtk.Align.FILL)
        self.progress_bar.set_can_target(False)
        self.progress_bar.set_visible(False)
        overlay.add_overlay(self.progress_bar)

        content_box.append(overlay)
        toolbar_view.set_content(content_box)

    # ── Tab Management (Hard Max 5) ─────────────────────────────────────

    def active_tab(self) -> Optional[BrowserTab]:
        for t in self.tabs:
            if t.tab_id == self.active_tab_id:
                return t
        return self.tabs[0] if self.tabs else None

    def open_new_tab(self, url: str = HOME_URI, switch_to: bool = True) -> Optional[BrowserTab]:
        """Open a new tab up to MAX_TABS; enforce strict 5-tab ceiling."""
        if len(self.tabs) >= MAX_TABS:
            if url != HOME_URI:
                cur = self.active_tab()
                if cur is not None:
                    self._navigate_tab(cur, url)
                    self._show_toast(f"Max {MAX_TABS} tabs reached — opened in current tab")
                    return cur
            self._show_toast(f"Maximum {MAX_TABS} tabs open — close a tab first")
            return None

        tid = self._next_tab_id
        self._next_tab_id += 1

        wv = WebKit.WebView(
            network_session=self.network_session,
            settings=self.settings,
            user_content_manager=self.ucm,
        )
        wv.set_vexpand(True)
        wv.set_hexpand(True)
        zoom_val = float(self.config.get("zoom_level", DEFAULT_ZOOM) or DEFAULT_ZOOM)
        wv.set_zoom_level(max(0.5, min(1.8, zoom_val)))

        tab = BrowserTab(tab_id=tid, webview=wv, uri=url)
        self.tabs.append(tab)
        self.tab_stack.add_named(wv, str(tid))

        wv.connect("load-changed", self._on_load_changed, tab)
        wv.connect("load-failed", self._on_load_failed, tab)
        wv.connect("notify::title", self._on_tab_title_changed, tab)
        wv.connect("notify::uri", self._on_tab_uri_changed, tab)
        wv.connect("notify::estimated-load-progress", self._on_tab_progress, tab)
        wv.connect("create", self._on_create_webview)
        wv.connect("web-process-terminated", self._on_web_process_terminated, tab)

        self._navigate_tab(tab, url)
        if switch_to or self.active_tab_id is None:
            self.switch_tab(tid)
        self._update_chrome()
        return tab

    def switch_tab(self, tab_id: int) -> None:
        self.active_tab_id = tab_id
        self.tab_stack.set_visible_child_name(str(tab_id))
        self._update_chrome()

    def close_tab(self, tab_id: Optional[int]) -> None:
        if tab_id is None:
            return
        idx = next((i for i, t in enumerate(self.tabs) if t.tab_id == tab_id), None)
        if idx is None:
            return

        tab = self.tabs.pop(idx)
        self.tab_stack.remove(tab.webview)
        tab.webview.terminate_web_process()

        if not self.tabs:
            self.active_tab_id = None
            self.open_new_tab(HOME_URI)
            return

        if self.active_tab_id == tab_id:
            next_idx = min(idx, len(self.tabs) - 1)
            self.switch_tab(self.tabs[next_idx].tab_id)
        else:
            self._update_chrome()

    def _navigate_tab(self, tab: BrowserTab, url: str) -> None:
        if url == HOME_URI:
            tab.uri = HOME_URI
            tab.title = "New Tab"
            tab.webview.load_html(
                _build_home_html(self.config.get("bookmarks", []), len(self.tabs)),
                HOME_URI,
            )
        else:
            tab.uri = url
            tab.webview.load_uri(url)

    def _update_chrome(self) -> None:
        self.tab_btn.set_label(f"{len(self.tabs)}/{MAX_TABS}")
        tab = self.active_tab()
        if not tab:
            return
        self.back_btn.set_sensitive(tab.webview.can_go_back())
        self.reload_btn.set_icon_name(
            "process-stop-symbolic" if tab.is_loading else "view-refresh-symbolic"
        )
        self.progress_bar.set_visible(tab.is_loading and 0.0 < tab.progress < 1.0)
        if self.progress_bar.get_visible():
            self.progress_bar.set_fraction(tab.progress)

        display_uri = "" if tab.uri == HOME_URI else tab.uri
        if not self.url_entry.has_focus():
            self._entry_syncing = True
            self.url_entry.set_text(display_uri)
            self._entry_syncing = False

    # ── Navigation & WebView Signals ────────────────────────────────────

    def _on_url_activate(self, entry: Gtk.Entry) -> None:
        tab = self.active_tab()
        if not tab:
            return
        url = normalize_input_to_url(entry.get_text())
        self._navigate_tab(tab, url)

    def _go_back(self) -> None:
        tab = self.active_tab()
        if tab and tab.webview.can_go_back():
            tab.webview.go_back()

    def _go_forward(self) -> None:
        tab = self.active_tab()
        if tab and tab.webview.can_go_forward():
            tab.webview.go_forward()

    def _reload_or_stop(self) -> None:
        tab = self.active_tab()
        if not tab:
            return
        if tab.is_loading:
            tab.webview.stop_loading()
        elif tab.uri == HOME_URI:
            self._navigate_tab(tab, HOME_URI)
        else:
            tab.webview.reload()

    def _on_load_changed(self, _wv: WebKit.WebView, ev: WebKit.LoadEvent, tab: BrowserTab) -> None:
        if ev == WebKit.LoadEvent.STARTED:
            tab.is_loading = True
        elif ev == WebKit.LoadEvent.FINISHED:
            tab.is_loading = False
            tab.progress = 1.0
        if tab.tab_id == self.active_tab_id:
            self._update_chrome()

    def _on_load_failed(
        self,
        _wv: WebKit.WebView,
        _ev: WebKit.LoadEvent,
        uri: str,
        error: GLib.Error,
        tab: BrowserTab,
    ) -> bool:
        tab.is_loading = False
        if error and error.code == 302:
            return True
        if tab.tab_id == self.active_tab_id:
            self._update_chrome()
            self._show_toast(error.message if error else f"Failed to load {uri}")
        return False

    def _on_web_process_terminated(
        self,
        _wv: WebKit.WebView,
        reason: WebKit.WebProcessTerminationReason,
        tab: BrowserTab,
    ) -> None:
        tab.is_loading = False
        if tab.tab_id == self.active_tab_id:
            self._update_chrome()
            self._show_toast(f"Tab stopped ({reason.value_nick}) — tap Reload")

    def _on_tab_title_changed(self, wv: WebKit.WebView, _pspec: object, tab: BrowserTab) -> None:
        tab.title = (wv.get_title() or "").strip() or (tab.uri if tab.uri != HOME_URI else "New Tab")

    def _on_tab_uri_changed(self, wv: WebKit.WebView, _pspec: object, tab: BrowserTab) -> None:
        uri = wv.get_uri() or HOME_URI
        tab.uri = uri
        if tab.tab_id == self.active_tab_id:
            self._update_chrome()

    def _on_tab_progress(self, wv: WebKit.WebView, _pspec: object, tab: BrowserTab) -> None:
        tab.progress = wv.get_estimated_load_progress()
        if tab.tab_id == self.active_tab_id:
            self._update_chrome()

    def _on_create_webview(
        self,
        _wv: WebKit.WebView,
        nav_action: WebKit.NavigationAction,
    ) -> Optional[WebKit.WebView]:
        req = nav_action.get_request()
        uri = req.get_uri() if req else ""
        if uri:
            self.open_new_tab(uri, switch_to=True)
        return None

    # ── Tabs & Bookmarks Dialogs ────────────────────────────────────────

    def _open_tabs_dialog(self) -> None:
        dlg = Adw.Dialog(title=f"Tabs ({len(self.tabs)}/{MAX_TABS})")
        dlg.set_content_width(340)
        dlg.set_content_height(420)

        tview = Adw.ToolbarView()
        hdr = Adw.HeaderBar()
        close_dlg = Gtk.Button(label="Done")
        close_dlg.connect("clicked", lambda *_: dlg.close())
        hdr.pack_start(close_dlg)

        new_btn = Gtk.Button(label="New Tab")
        new_btn.add_css_class("suggested-action")
        new_btn.set_sensitive(len(self.tabs) < MAX_TABS)
        new_btn.connect("clicked", lambda *_: (dlg.close(), self.open_new_tab(HOME_URI)))
        hdr.pack_end(new_btn)
        tview.add_top_bar(hdr)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(14)
        box.set_margin_start(10)
        box.set_margin_end(10)

        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        lb.add_css_class("boxed-list")

        for tab in list(self.tabs):
            row = Gtk.ListBoxRow()
            row._tab_id = tab.tab_id  # type: ignore[attr-defined]
            outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.add_css_class("tab-row")

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            col.set_hexpand(True)

            prefix = "● " if tab.tab_id == self.active_tab_id else ""
            t_lbl = Gtk.Label(label=f"{prefix}{tab.title}")
            t_lbl.set_halign(Gtk.Align.START)
            t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            t_lbl.add_css_class("tab-title")
            col.append(t_lbl)

            u_lbl = Gtk.Label(label="Home" if tab.uri == HOME_URI else tab.uri)
            u_lbl.set_halign(Gtk.Align.START)
            u_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            u_lbl.add_css_class("tab-url")
            col.append(u_lbl)
            outer.append(col)

            x_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
            x_btn.add_css_class("flat")
            x_btn.set_valign(Gtk.Align.CENTER)
            x_btn.connect(
                "clicked",
                lambda _b, tid=tab.tab_id: (dlg.close(), self.close_tab(tid)),
            )
            outer.append(x_btn)

            row.set_child(outer)
            lb.append(row)

        lb.connect(
            "row-activated",
            lambda _l, r: (dlg.close(), self.switch_tab(getattr(r, "_tab_id"))),
        )
        box.append(lb)

        scroll.set_child(box)
        tview.set_content(scroll)
        dlg.set_child(tview)
        dlg.present(self)

    def _bookmark_current_page(self) -> None:
        tab = self.active_tab()
        if not tab or tab.uri == HOME_URI:
            self._show_toast("Open a webpage to bookmark it.")
            return
        bms = list(self.config.get("bookmarks", []))
        if any(b.get("url") == tab.uri for b in bms):
            self._show_toast("Already bookmarked")
            return
        bms.insert(0, {"title": tab.title or tab.uri, "url": tab.uri})
        self.config["bookmarks"] = bms
        save_config(self.config)
        self._show_toast("Bookmark saved")

    def _open_bookmarks_dialog(self) -> None:
        dlg = Adw.Dialog(title="Bookmarks")
        dlg.set_content_width(340)
        dlg.set_content_height(420)

        tview = Adw.ToolbarView()
        hdr = Adw.HeaderBar()
        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda *_: dlg.close())
        hdr.pack_start(close_btn)
        tview.add_top_bar(hdr)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(14)
        box.set_margin_start(10)
        box.set_margin_end(10)

        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        lb.add_css_class("boxed-list")

        for idx, bm in enumerate(self.config.get("bookmarks", [])):
            row = Gtk.ListBoxRow()
            row._bm_url = bm["url"]  # type: ignore[attr-defined]
            outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.add_css_class("tab-row")

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            col.set_hexpand(True)
            tl = Gtk.Label(label=bm.get("title") or bm["url"])
            tl.set_halign(Gtk.Align.START)
            tl.set_ellipsize(Pango.EllipsizeMode.END)
            tl.add_css_class("tab-title")
            col.append(tl)

            ul = Gtk.Label(label=bm["url"])
            ul.set_halign(Gtk.Align.START)
            ul.set_ellipsize(Pango.EllipsizeMode.END)
            ul.add_css_class("tab-url")
            col.append(ul)
            outer.append(col)

            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.connect(
                "clicked",
                lambda _b, i=idx: self._delete_bookmark(i, dlg),
            )
            outer.append(del_btn)

            row.set_child(outer)
            lb.append(row)

        def on_bm_activated(_l: Gtk.ListBox, r: Gtk.ListBoxRow) -> None:
            url = getattr(r, "_bm_url", None)
            dlg.close()
            if url:
                cur = self.active_tab()
                if cur is not None:
                    self._navigate_tab(cur, url)

        lb.connect("row-activated", on_bm_activated)
        box.append(lb)

        scroll.set_child(box)
        tview.set_content(scroll)
        dlg.set_child(tview)
        dlg.present(self)

    def _delete_bookmark(self, idx: int, dlg: Adw.Dialog) -> None:
        bms = list(self.config.get("bookmarks", []))
        if 0 <= idx < len(bms):
            bms.pop(idx)
            self.config["bookmarks"] = bms
            save_config(self.config)
        dlg.close()
        self._open_bookmarks_dialog()

    # ── Options, Find & Downloads ───────────────────────────────────────

    def _on_find_changed(self, entry: Gtk.SearchEntry) -> None:
        tab = self.active_tab()
        if not tab:
            return
        query = entry.get_text()
        fc = tab.webview.get_find_controller()
        if query:
            fc.search(query, WebKit.FindOptions.CASE_INSENSITIVE | WebKit.FindOptions.WRAP_AROUND, 200)
        else:
            fc.search_finish()

    def _find_next(self) -> None:
        tab = self.active_tab()
        if tab:
            tab.webview.get_find_controller().search_next()

    def _on_toggle_adblock(self, action: Gio.SimpleAction, _param: object) -> None:
        new_val = not bool(action.get_state().get_boolean())
        action.set_state(GLib.Variant.new_boolean(new_val))
        self.config["adblock_enabled"] = new_val
        save_config(self.config)
        if new_val and self._adblock_filter is not None:
            self.ucm.add_filter(self._adblock_filter)
        else:
            self.ucm.remove_all_filters()
        self._show_toast("Ad blocker enabled" if new_val else "Ad blocker paused")

    def _on_toggle_desktop(self, action: Gio.SimpleAction, _param: object) -> None:
        new_val = not bool(action.get_state().get_boolean())
        action.set_state(GLib.Variant.new_boolean(new_val))
        self.config["desktop_mode"] = new_val
        save_config(self.config)
        self.settings.set_user_agent(DESKTOP_UA if new_val else MOBILE_UA)
        tab = self.active_tab()
        if tab and tab.uri != HOME_URI:
            tab.webview.reload()
        self._show_toast("Desktop UA active" if new_val else "Mobile UA active")

    def _on_zoom_action(self, _act: Gio.SimpleAction, _param: object, delta: float) -> None:
        tab = self.active_tab()
        base = tab.webview.get_zoom_level() if tab else float(self.config.get("zoom_level", DEFAULT_ZOOM))
        new_zoom = DEFAULT_ZOOM if delta == 0.0 else max(0.5, min(1.8, round(base + delta, 2)))
        for t in self.tabs:
            t.webview.set_zoom_level(new_zoom)
        self.config["zoom_level"] = new_zoom
        save_config(self.config)
        self._show_toast(f"Zoom {int(round(new_zoom * 100))}%")

    def _on_download_started(self, _sess: WebKit.NetworkSession, download: WebKit.Download) -> None:
        downloads = Path.home() / "Downloads"
        downloads.mkdir(parents=True, exist_ok=True)

        def on_decide_dest(dl: WebKit.Download, suggested: str) -> bool:
            safe_name = os.path.basename(suggested or "download.bin")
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

    def _confirm_clear_data(self) -> None:
        dlg = Adw.AlertDialog(
            heading="Clear Browsing Data?",
            body="This removes cached pages and cookies across PineBrowse tabs.",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clear", "Clear")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def on_resp(d: Adw.AlertDialog, res: Gio.AsyncResult) -> None:
            if d.choose_finish(res) == "clear":
                self.network_session.get_website_data_manager().clear(
                    WebKit.WebsiteDataTypes.ALL, 0, None, None
                )
                self._show_toast("Cleared browsing cache and cookies")

        dlg.choose(self, None, on_resp)

    def _show_toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=message))


class PineBrowseApp(Adw.Application):
    """Libadwaita application wrapper for PineBrowse."""

    def __init__(self, flags: Gio.ApplicationFlags = Gio.ApplicationFlags.HANDLES_OPEN) -> None:
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: Optional[PineBrowseWindow] = None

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
            self.window = PineBrowseWindow(self)
        self.window.present()

    def do_open(self, files: list[Gio.File], _n_files: int, _hint: str) -> None:
        uris = [f.get_uri() for f in files if f and f.get_uri()]
        if self.window is None:
            self.window = PineBrowseWindow(self, uris[0] if uris else None)
            uris = uris[1:]
        for u in uris:
            self.window.open_new_tab(u, switch_to=True)
        self.window.present()

    def quit_cleanly(self) -> None:
        if self.window is not None:
            self.window.close()
        self.quit()

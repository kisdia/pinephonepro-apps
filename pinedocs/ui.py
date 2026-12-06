"""Mobile-first GTK4 + Libadwaita UI for PineDocs offline PinePhone Pro documentation browser."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, CATEGORIES, CATEGORY_LABELS
from .models import DocEntry, SearchHit
from .renderer import markdown_inline_to_pango, render_markdown_into
from .scraper import fetch_online_docs
from .store import DocStore


class PineDocsWindow(Adw.ApplicationWindow):
    """Responsive 360px PinePhone Pro offline documentation browser and FTS5 search UI."""

    def __init__(self, app: Adw.Application, store: Optional[DocStore] = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.store = store or DocStore()

        self._active_category = "all"
        self._suppress_cat_toggle = False
        self._cat_buttons: Dict[str, Gtk.ToggleButton] = {}
        self._search_timer_id: Optional[int] = None
        self._sync_busy = False
        self._cleaned_up = False
        self._current_doc: Optional[DocEntry] = None
        self._font_scale = 1.0
        self._hits: List[SearchHit] = []

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pinedocs-window")

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self._refresh_category_counts()
        self._run_search()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.nav_view = Adw.NavigationView()
        self.toast_overlay.set_child(self.nav_view)
        self.set_content(self.toast_overlay)

        self._build_browse_page()
        self._build_reader_page()

    def _build_browse_page(self) -> None:
        tv = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self.browse_title = Adw.WindowTitle(title=APP_NAME, subtitle="Offline PinePhone Pro Docs")
        header.set_title_widget(self.browse_title)

        self.saved_quick_btn = Gtk.ToggleButton(
            icon_name="starred-symbolic",
            tooltip_text="Show Saved / Bookmarked Docs",
        )
        self.saved_quick_btn.connect("toggled", self._on_saved_quick_toggled)
        header.pack_start(self.saved_quick_btn)

        sync_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.sync_spinner = Gtk.Spinner()
        self.sync_icon = Gtk.Image.new_from_icon_name("view-refresh-symbolic")
        sync_box.append(self.sync_spinner)
        sync_box.append(self.sync_icon)
        self.sync_btn = Gtk.Button(child=sync_box, tooltip_text="Sync Live Online Docs")
        self.sync_btn.connect("clicked", lambda *_: self.sync_online_async())
        header.pack_end(self.sync_btn)
        tv.add_top_bar(header)

        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        self.search_entry = Gtk.SearchEntry(
            placeholder_text="Search PinePhone Pro docs, drivers, kernel…"
        )
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_: self._run_search())
        outer.append(self.search_entry)

        # Category Filter Chips
        cscroll = Gtk.ScrolledWindow()
        cscroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        cscroll.set_propagate_natural_height(True)
        cbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for key, label in CATEGORIES:
            btn = Gtk.ToggleButton(label=label, active=(key == "all"))
            btn.add_css_class("cat-chip")
            btn.connect("toggled", self._on_category_toggled, key)
            self._cat_buttons[key] = btn
            cbox.append(btn)
        cscroll.set_child(cbox)
        outer.append(cscroll)

        self.results_status_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.results_status_lbl.add_css_class("dim-label")
        self.results_status_lbl.add_css_class("meta-line")
        outer.append(self.results_status_lbl)

        self.results_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.results_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.results_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.results_scroll.set_child(self.results_list)
        outer.append(self.results_scroll)

        tv.set_content(outer)
        self.browse_page = Adw.NavigationPage(title=APP_NAME, tag="browse", child=tv)
        self.nav_view.add(self.browse_page)

    def _build_reader_page(self) -> None:
        tv = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self.reader_title_widget = Adw.WindowTitle(title="Article", subtitle="")
        header.set_title_widget(self.reader_title_widget)

        zoom_out = Gtk.Button(label="A-", tooltip_text="Decrease Text Size")
        zoom_out.add_css_class("flat")
        zoom_out.connect("clicked", lambda *_: self._adjust_font_scale(-0.12))

        zoom_in = Gtk.Button(label="A+", tooltip_text="Increase Text Size")
        zoom_in.add_css_class("flat")
        zoom_in.connect("clicked", lambda *_: self._adjust_font_scale(+0.12))

        self.find_btn = Gtk.ToggleButton(icon_name="edit-find-symbolic", tooltip_text="Find in Article")
        self.find_btn.connect("toggled", self._on_find_toggled)

        self.bookmark_btn = Gtk.Button(icon_name="non-starred-symbolic", tooltip_text="Bookmark Article")
        self.bookmark_btn.connect("clicked", lambda *_: self._on_toggle_current_bookmark())

        copy_doc_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Article Markdown")
        copy_doc_btn.connect("clicked", lambda *_: self._copy_current_article())

        header.pack_end(copy_doc_btn)
        header.pack_end(self.bookmark_btn)
        header.pack_end(self.find_btn)
        header.pack_end(zoom_in)
        header.pack_end(zoom_out)
        tv.add_top_bar(header)

        # Collapsible in-article search bar
        self.find_bar = Gtk.SearchBar()
        fbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.find_entry = Gtk.SearchEntry(placeholder_text="Find in article…", hexpand=True)
        self.find_entry.connect("search-changed", lambda *_: self._render_current_doc())
        self.find_count_lbl = Gtk.Label(label="")
        self.find_count_lbl.add_css_class("dim-label")
        fbox.append(self.find_entry)
        fbox.append(self.find_count_lbl)
        self.find_bar.set_child(fbox)
        self.find_bar.connect_entry(self.find_entry)

        content_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content_wrap.append(self.find_bar)

        self.reader_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.reader_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        reader_inner = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=10,
            margin_bottom=16,
            margin_start=12,
            margin_end=12,
        )

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.reader_cat_pill = Gtk.Label(label="")
        self.reader_cat_pill.add_css_class("pill-cat")
        self.reader_source_lbl = Gtk.Label(label="", xalign=0, hexpand=True, wrap=True)
        self.reader_source_lbl.add_css_class("dim-label")
        self.reader_source_lbl.add_css_class("meta-line")
        meta_row.append(self.reader_cat_pill)
        meta_row.append(self.reader_source_lbl)
        reader_inner.append(meta_row)

        self.reader_crumb_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.reader_crumb_lbl.add_css_class("dim-label")
        self.reader_crumb_lbl.add_css_class("meta-line")
        reader_inner.append(self.reader_crumb_lbl)

        self.reader_url_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.reader_url_lbl.set_wrap_mode(2)
        self.reader_url_btn = Gtk.Button(child=self.reader_url_lbl)
        self.reader_url_btn.add_css_class("flat")
        self.reader_url_btn.add_css_class("link-pill")
        self.reader_url_btn.connect("clicked", lambda *_: self._copy_current_url())
        reader_inner.append(self.reader_url_btn)

        self.reader_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        reader_inner.append(self.reader_body)

        self.reader_scroll.set_child(reader_inner)
        content_wrap.append(self.reader_scroll)
        tv.set_content(content_wrap)

        # Prev / Next Bottom Navigation
        bottom_bar = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_top=6,
            margin_bottom=6,
            margin_start=10,
            margin_end=10,
        )
        self.prev_btn = Gtk.Button(label="← Previous")
        self.prev_btn.add_css_class("pill")
        self.prev_btn.set_hexpand(True)
        self.prev_btn.connect("clicked", lambda *_: self._navigate_neighbor(-1))

        self.next_btn = Gtk.Button(label="Next →")
        self.next_btn.add_css_class("pill")
        self.next_btn.set_hexpand(True)
        self.next_btn.connect("clicked", lambda *_: self._navigate_neighbor(+1))

        bottom_bar.append(self.prev_btn)
        bottom_bar.append(self.next_btn)
        tv.add_bottom_bar(bottom_bar)

        self.reader_page = Adw.NavigationPage(title="Article", tag="reader", child=tv)

    # ------------------------------------------------------------------
    # Browse & Search Logic
    # ------------------------------------------------------------------
    def _clear_box(self, box: Gtk.Box) -> None:
        ch = box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            box.remove(ch)
            ch = nxt

    def _refresh_category_counts(self) -> None:
        counts = self.store.category_counts()
        stats = self.store.get_stats()
        self.browse_title.set_subtitle(f"{stats['total_docs']} docs · Offline Ready")
        for key, label in CATEGORIES:
            btn = self._cat_buttons.get(key)
            if btn is not None:
                n = counts.get(key, 0)
                btn.set_label(f"{label} ({n})")

    def _on_saved_quick_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._suppress_cat_toggle:
            return
        target = "saved" if btn.get_active() else "all"
        target_btn = self._cat_buttons.get(target)
        if target_btn is not None:
            target_btn.set_active(True)

    def _on_category_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if self._suppress_cat_toggle:
            return
        if not btn.get_active():
            if self._active_category == key:
                self._suppress_cat_toggle = True
                btn.set_active(True)
                self._suppress_cat_toggle = False
            return
        self._suppress_cat_toggle = True
        for k, b in self._cat_buttons.items():
            b.set_active(k == key)
        self.saved_quick_btn.set_active(key == "saved")
        self._suppress_cat_toggle = False
        self._active_category = key
        self._run_search()

    def _on_search_changed(self, *_args) -> None:
        if self._search_timer_id is not None:
            try:
                GLib.source_remove(self._search_timer_id)
            except Exception:
                pass
        self._search_timer_id = GLib.timeout_add(90, self._debounced_search)

    def _debounced_search(self) -> bool:
        self._search_timer_id = None
        if not self._cleaned_up:
            self._run_search()
        return False

    def _run_search(self) -> None:
        query = self.search_entry.get_text().strip()
        hits = self.store.search(query=query, category=self._active_category, limit=160)
        self._hits = hits
        self._clear_box(self.results_list)

        cat_label = CATEGORY_LABELS.get(self._active_category, self._active_category)
        if query:
            self.results_status_lbl.set_text(f'{len(hits)} match(es) for "{query}" in {cat_label}')
        else:
            stats = self.store.get_stats()
            self.results_status_lbl.set_text(f"{len(hits)} document(s) in {cat_label} · Last sync: {stats['last_sync']}")

        if not hits:
            empty = Gtk.Label(
                label="No matching documentation found.\nTry simpler keywords like 'Tow-Boot', 'brcmfmac', 'rk818', or 'EG25'.",
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("dim-label")
            self.results_list.append(empty)
            return

        for hit in hits:
            self.results_list.append(self._make_hit_card(hit, query))

    def _make_hit_card(self, hit: SearchHit, query: str) -> Gtk.Widget:
        btn = Gtk.Button()
        btn.add_css_class("doc-row")
        btn.connect("clicked", lambda *_a, slug=hit.slug: self.open_doc(slug))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        cat_lbl = Gtk.Label(label=CATEGORY_LABELS.get(hit.category, hit.category))
        cat_lbl.add_css_class("pill-cat")
        top.append(cat_lbl)

        src_lbl = Gtk.Label(label=hit.source_name, xalign=0, hexpand=True, wrap=True)
        src_lbl.add_css_class("dim-label")
        src_lbl.add_css_class("meta-line")
        top.append(src_lbl)

        if hit.bookmarked:
            star = Gtk.Image.new_from_icon_name("starred-symbolic")
            star.add_css_class("bookmark-star")
            top.append(star)
        box.append(top)

        title_lbl = Gtk.Label(label=hit.title, xalign=0, wrap=True)
        title_lbl.add_css_class("heading")
        box.append(title_lbl)

        if hit.breadcrumb and hit.breadcrumb != hit.title:
            crumb = Gtk.Label(label=hit.breadcrumb, xalign=0, wrap=True)
            crumb.add_css_class("dim-label")
            crumb.add_css_class("meta-line")
            box.append(crumb)

        if hit.snippet:
            snip_lbl = Gtk.Label(xalign=0, wrap=True)
            snip_lbl.add_css_class("doc-snippet")
            markup = self._format_fts_snippet(hit.snippet, query)
            snip_lbl.set_markup(markup)
            box.append(snip_lbl)

        btn.set_child(box)
        return btn

    @staticmethod
    def _format_fts_snippet(raw: str, query: str) -> str:
        """Convert FTS5 «...» match delimiters into highlighted Pango spans safely."""
        parts: List[str] = []
        pos = 0
        for idx, ch in enumerate(raw):
            if ch == "«":
                parts.append(GLib.markup_escape_text(raw[pos:idx]))
                pos = idx + 1
            elif ch == "»":
                parts.append('<span background="#3a4c6e" foreground="#ffffff"><b>' + GLib.markup_escape_text(raw[pos:idx]) + "</b></span>")
                pos = idx + 1
        if pos < len(raw):
            rem = raw[pos:]
            if "«" not in raw and query:
                markup, _ = markdown_inline_to_pango(rem, query)
                parts.append(markup)
            else:
                parts.append(GLib.markup_escape_text(rem))
        return "".join(parts)

    # ------------------------------------------------------------------
    # Article Reader Logic
    # ------------------------------------------------------------------
    def open_doc(self, slug: str) -> None:
        doc = self.store.get_doc(slug)
        if doc is None:
            self.toast_overlay.add_toast(Adw.Toast(title="Document not found"))
            return
        self._current_doc = doc
        self._update_reader_header_and_nav()
        self._render_current_doc()
        vadj = self.reader_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        if self.nav_view.get_visible_page() != self.reader_page:
            self.nav_view.push(self.reader_page)

    def _update_reader_header_and_nav(self) -> None:
        doc = self._current_doc
        if doc is None:
            return
        self.reader_page.set_title(doc.title)
        self.reader_title_widget.set_title(doc.title)
        self.reader_title_widget.set_subtitle(CATEGORY_LABELS.get(doc.category, doc.category))
        self.reader_cat_pill.set_text(CATEGORY_LABELS.get(doc.category, doc.category))
        upd = f" · {doc.updated_at}" if doc.updated_at else ""
        self.reader_source_lbl.set_text(f"{doc.source_name}{upd}")
        self.reader_crumb_lbl.set_text(doc.breadcrumb)
        if doc.source_url:
            self.reader_url_lbl.set_text(f"Source: {doc.source_url}")
            self.reader_url_btn.set_visible(True)
        else:
            self.reader_url_btn.set_visible(False)

        saved = self.store.is_bookmarked(doc.slug)
        self.bookmark_btn.set_icon_name("starred-symbolic" if saved else "non-starred-symbolic")

        prev_slug, next_slug = self.store.get_neighbors(doc.slug, self._active_category)
        self.prev_btn.set_sensitive(prev_slug is not None)
        self.next_btn.set_sensitive(next_slug is not None)

    def _render_current_doc(self) -> None:
        doc = self._current_doc
        if doc is None:
            return
        fq = self.find_entry.get_text().strip() if self.find_bar.get_search_mode() else ""
        hits = render_markdown_into(
            self.reader_body,
            doc.content_md,
            font_scale=self._font_scale,
            find_query=fq,
            on_copy=self._copy_text,
        )
        if fq:
            self.find_count_lbl.set_text(f"{hits} hit(s)")
        else:
            self.find_count_lbl.set_text("")

    def _adjust_font_scale(self, delta: float) -> None:
        self._font_scale = max(0.82, min(1.48, self._font_scale + delta))
        self._render_current_doc()

    def _on_find_toggled(self, btn: Gtk.ToggleButton) -> None:
        active = btn.get_active()
        self.find_bar.set_search_mode(active)
        if active:
            self.find_entry.grab_focus()
        self._render_current_doc()

    def _on_toggle_current_bookmark(self) -> None:
        if self._current_doc is None:
            return
        saved = self.store.toggle_bookmark(self._current_doc.slug)
        self._update_reader_header_and_nav()
        self._refresh_category_counts()
        self._run_search()
        self.toast_overlay.add_toast(Adw.Toast(title="Bookmarked" if saved else "Removed bookmark"))

    def _navigate_neighbor(self, direction: int) -> None:
        if self._current_doc is None:
            return
        prev_slug, next_slug = self.store.get_neighbors(self._current_doc.slug, self._active_category)
        target = prev_slug if direction < 0 else next_slug
        if target:
            self.open_doc(target)

    def _copy_current_article(self) -> None:
        if self._current_doc is not None:
            self._copy_text(self._current_doc.content_md, "Article Markdown copied")

    def _copy_current_url(self) -> None:
        if self._current_doc is not None and self._current_doc.source_url:
            self._copy_text(self._current_doc.source_url, "Source link copied")

    def _copy_text(self, text: str, toast_msg: str) -> None:
        disp = Gdk.Display.get_default()
        if disp is not None:
            disp.get_clipboard().set(text)
            self.toast_overlay.add_toast(Adw.Toast(title=toast_msg))

    # ------------------------------------------------------------------
    # Online Sync (Safe Offline Fallback)
    # ------------------------------------------------------------------
    def sync_online_async(self) -> None:
        if self._sync_busy or self._cleaned_up:
            return
        self._sync_busy = True
        self.sync_btn.set_sensitive(False)
        self.sync_icon.set_visible(False)
        self.sync_spinner.start()

        def work() -> None:
            entries, warnings = fetch_online_docs(timeout=15.0)
            updated = self.store.replace_sources(entries) if entries else 0
            GLib.idle_add(done, updated, warnings)

        def done(updated: int, warnings: List[str]) -> bool:
            if self._cleaned_up:
                return False
            self._sync_busy = False
            self.sync_btn.set_sensitive(True)
            self.sync_spinner.stop()
            self.sync_icon.set_visible(True)
            if updated > 0:
                self._refresh_category_counts()
                self._run_search()
                if self._current_doc is not None:
                    refreshed = self.store.get_doc(self._current_doc.slug)
                    if refreshed is not None:
                        self._current_doc = refreshed
                        self._update_reader_header_and_nav()
                        self._render_current_doc()
                suffix = f" ({len(warnings)} source warn)" if warnings else ""
                self.toast_overlay.add_toast(Adw.Toast(title=f"Synced {updated} online sections{suffix}"))
            else:
                self.toast_overlay.add_toast(Adw.Toast(title="Offline — keeping bundled local docs"))
            return False

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._search_timer_id is not None:
            try:
                GLib.source_remove(self._search_timer_id)
            except Exception:
                pass
            self._search_timer_id = None

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineDocsApp(Adw.Application):
    """Single-instance GTK4/Libadwaita PineDocs application."""

    def __init__(self, store: Optional[DocStore] = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._store = store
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
            win = PineDocsWindow(self, store=self._store)
        win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineDocsWindow):
            win.cleanup()
        self.quit()

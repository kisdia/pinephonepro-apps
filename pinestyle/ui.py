"""Mobile-first GTK4 + Libadwaita UI for PineStyle (<= 360px width)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from . import APP_ID, APP_NAME
from .favorites import DesktopApp, DesktopCatalog, FavoritesManager
from .icons import (
    ICON_GLYPHS,
    ICON_PALETTES,
    ICON_SHAPES,
    IconOverrideManager,
    generate_custom_svg,
    list_installed_icon_names,
)
from .theme import (
    get_active_wallpaper,
    get_color_scheme,
    get_icon_theme,
    get_text_scale,
    list_icon_themes,
    list_wallpapers,
    set_color_scheme,
    set_icon_theme,
    set_text_scale,
    set_wallpaper,
)


def _clear_box(box: Gtk.Box) -> None:
    ch = box.get_first_child()
    while ch is not None:
        nxt = ch.get_next_sibling()
        box.remove(ch)
        ch = nxt


def _clear_grid(grid: Gtk.Grid) -> None:
    ch = grid.get_first_child()
    while ch is not None:
        nxt = ch.get_next_sibling()
        grid.remove(ch)
        ch = nxt


def make_icon_image(icon_value: str, size: int = 36) -> Gtk.Image:
    """Create a Gtk.Image from either an image file path or a named theme icon."""
    img = Gtk.Image()
    img.set_pixel_size(size)
    val = (icon_value or "").strip()
    if val.startswith("/") and Path(val).exists():
        try:
            tex = Gdk.Texture.new_from_filename(val)
            img.set_from_paintable(tex)
            return img
        except Exception:
            pass
    img.set_from_icon_name(val or "application-x-executable")
    return img


class PineStyleWindow(Adw.ApplicationWindow):
    """Responsive 360x680 Phosh Favorites, App Icon & Styling window."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        catalog: Optional[DesktopCatalog] = None,
        favorites: Optional[FavoritesManager] = None,
        icons: Optional[IconOverrideManager] = None,
    ) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.catalog = catalog or DesktopCatalog()
        self.favorites = favorites or FavoritesManager()
        self.icons = icons or IconOverrideManager()

        self._apps_by_id: Dict[str, DesktopApp] = {}
        self._icon_filter = "favorites"
        self._icon_filter_btns: Dict[str, Gtk.ToggleButton] = {}
        self._suppress_filter = False
        self._show_preview = True

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pinestyle-window")

        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toast_overlay.set_child(tv)
        self.set_content(self.toast_overlay)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Home & Icons"))

        self.undo_btn = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Undo Favorite Change")
        self.undo_btn.connect("clicked", lambda *_: self._on_undo())
        header.pack_start(self.undo_btn)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Rescan Apps & Icons")
        refresh_btn.connect("clicked", lambda *_: self.refresh_all())
        header.pack_end(refresh_btn)

        tv.add_top_bar(header)

        self.view_stack = Adw.ViewStack()
        tv.set_content(self.view_stack)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        tv.add_bottom_bar(self.switcher_bar)

        self._build_favorites_tab()
        self._build_icons_tab()
        self._build_look_tab()

    # ------------------------------------------------------------------
    # Tab 1: Home-Screen Favorites Organizer
    # ------------------------------------------------------------------
    def _build_favorites_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        # Compact Top Action Bar (fits cleanly inside 340px content width)
        bar_scr = Gtk.ScrolledWindow()
        bar_scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        bar_scr.set_propagate_natural_height(True)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        add_btn = Gtk.Button(label="+ Add App")
        add_btn.add_css_class("suggested-action")
        add_btn.add_css_class("chip-btn")
        add_btn.connect("clicked", lambda *_: self.open_add_favorite_dialog())

        sort_btn = Gtk.Button(label="Sort A–Z")
        sort_btn.add_css_class("chip-btn")
        sort_btn.connect("clicked", lambda *_: self._on_sort_favorites())

        self.preview_btn = Gtk.ToggleButton(label="Grid", active=True)
        self.preview_btn.add_css_class("chip-btn")
        self.preview_btn.connect("toggled", self._on_toggle_preview)

        self.fav_count_lbl = Gtk.Label(label="0 apps")
        self.fav_count_lbl.add_css_class("dim-label")

        for w in (add_btn, sort_btn, self.preview_btn, self.fav_count_lbl):
            bar.append(w)
        bar_scr.set_child(bar)
        outer.append(bar_scr)

        # Live 4-Column Phosh Home-Screen Preview
        self.preview_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.preview_frame.add_css_class("grid-preview-card")
        phdr = Gtk.Label(label="Phosh Home Grid Preview (Drag or tap arrows below)", xalign=0, wrap=True)
        phdr.add_css_class("dim-label")
        self.preview_frame.append(phdr)

        p_scr = Gtk.ScrolledWindow()
        p_scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        p_scr.set_min_content_height(130)
        p_scr.set_max_content_height(190)
        self.preview_grid = Gtk.Grid(column_spacing=4, row_spacing=6, column_homogeneous=True)
        p_scr.set_child(self.preview_grid)
        self.preview_frame.append(p_scr)
        outer.append(self.preview_frame)

        # Reorderable Favorites List
        self.fav_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.fav_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "favorites", "Favorites", "view-grid-symbolic")

    # ------------------------------------------------------------------
    # Tab 2: App Icon Customizer
    # ------------------------------------------------------------------
    def _build_icons_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        self.icon_search = Gtk.SearchEntry(placeholder_text="Search apps to change icon…")
        self.icon_search.connect("search-changed", lambda *_: self._render_icons_list())
        outer.append(self.icon_search)

        fscr = Gtk.ScrolledWindow()
        fscr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        fscr.set_propagate_natural_height(True)
        fbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for key, lbl in (("favorites", "Favorites"), ("all", "All Apps"), ("custom", "Customized")):
            b = Gtk.ToggleButton(label=lbl, active=(key == "favorites"))
            b.add_css_class("chip-btn")
            b.connect("toggled", self._on_icon_filter_toggled, key)
            self._icon_filter_btns[key] = b
            fbox.append(b)
        fscr.set_child(fbox)
        outer.append(fscr)

        self.icons_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.icons_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "icons", "App Icons", "applications-graphics-symbolic")

    # ------------------------------------------------------------------
    # Tab 3: Wallpaper & Theme Look
    # ------------------------------------------------------------------
    def _build_look_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        scr.set_child(body)
        outer.append(scr)

        # Theme & Display Settings
        tcard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        tcard.add_css_class("style-card")
        thdr = Gtk.Label(label="Shell Look & Scale", xalign=0)
        thdr.add_css_class("heading")
        tcard.append(thdr)

        schemes = [("default", "System Default"), ("prefer-dark", "Prefer Dark"), ("prefer-light", "Prefer Light")]
        cur_sch = get_color_scheme()
        self.scheme_dd = Gtk.DropDown.new_from_strings([lbl for _, lbl in schemes])
        idx_s = next((i for i, (k, _) in enumerate(schemes) if k == cur_sch), 0)
        self.scheme_dd.set_selected(idx_s)
        self.scheme_dd.connect(
            "notify::selected",
            lambda dd, _p: set_color_scheme(schemes[dd.get_selected()][0]),
        )

        themes = list_icon_themes()
        cur_th = get_icon_theme()
        self.theme_dd = Gtk.DropDown.new_from_strings(themes)
        if cur_th in themes:
            self.theme_dd.set_selected(themes.index(cur_th))
        self.theme_dd.connect(
            "notify::selected",
            lambda dd, _p, lst=themes: (set_icon_theme(lst[dd.get_selected()]), self.refresh_all()),
        )

        scale_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        slbl = Gtk.Label(label="Text Scale:", xalign=0, hexpand=True)
        slbl.add_css_class("dim-label")
        self.scale_spin = Gtk.SpinButton.new_with_range(0.85, 1.35, 0.05)
        self.scale_spin.set_value(get_text_scale())
        self.scale_spin.connect("value-changed", lambda sp: set_text_scale(sp.get_value()))
        scale_row.append(slbl)
        scale_row.append(self.scale_spin)

        for label_txt, widget in (("Color Scheme", self.scheme_dd), ("System Icon Theme", self.theme_dd)):
            lbl = Gtk.Label(label=label_txt, xalign=0)
            lbl.add_css_class("dim-label")
            tcard.append(lbl)
            tcard.append(widget)
        tcard.append(scale_row)
        body.append(tcard)

        whdr = Gtk.Label(label="Home & Lockscreen Wallpapers", xalign=0)
        whdr.add_css_class("heading")
        body.append(whdr)

        self.wallpaper_grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True)
        body.append(self.wallpaper_grid)

        self.view_stack.add_titled_with_icon(outer, "look", "Look", "preferences-desktop-wallpaper-symbolic")

    # ------------------------------------------------------------------
    # Refresh & Rendering
    # ------------------------------------------------------------------
    def refresh_all(self) -> None:
        favs = self.favorites.get_favorites()
        custom_ids = self.icons.custom_desktop_ids()
        self._apps_by_id = self.catalog.scan(favorites=favs, custom_ids=custom_ids)
        self.undo_btn.set_sensitive(self.favorites.can_undo())
        self._render_favorites(favs)
        self._render_icons_list()
        self._render_wallpapers()

    def _on_undo(self) -> None:
        self.favorites.undo()
        self.refresh_all()
        self.toast_overlay.add_toast(Adw.Toast(title="Undid last favorite order change"))

    def _on_sort_favorites(self) -> None:
        names = {did: app.name for did, app in self._apps_by_id.items()}
        self.favorites.sort_alpha(names)
        self.refresh_all()
        self.toast_overlay.add_toast(Adw.Toast(title="Sorted home-screen favorites A–Z"))

    def _on_toggle_preview(self, btn: Gtk.ToggleButton) -> None:
        self._show_preview = bool(btn.get_active())
        self.preview_frame.set_visible(self._show_preview)

    def _render_favorites(self, favs: List[str]) -> None:
        self.fav_count_lbl.set_text(f"{len(favs)} pinned")

        # 4-Column Home-Screen Grid Preview
        _clear_grid(self.preview_grid)
        for idx, did in enumerate(favs):
            app = self._apps_by_id.get(did)
            name = app.name if app else did.removesuffix(".desktop")
            icon = app.icon if app else "application-x-executable"

            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, halign=Gtk.Align.CENTER)
            tile.add_css_class("grid-tile")
            tile.append(make_icon_image(icon, size=32))
            lbl = Gtk.Label(
                label=name[:11],
                ellipsize=Pango.EllipsizeMode.END,
                max_width_chars=10,
                halign=Gtk.Align.CENTER,
            )
            lbl.add_css_class("grid-tile-label")
            tile.append(lbl)
            self.preview_grid.attach(tile, idx % 4, idx // 4, 1, 1)

        # Reorderable Rows
        _clear_box(self.fav_list)
        if not favs:
            empty = Gtk.Label(label="No favorite apps pinned. Tap '+ Add App' above.", xalign=0, wrap=True)
            empty.add_css_class("dim-label")
            self.fav_list.append(empty)
            return

        total = len(favs)
        for idx, did in enumerate(favs):
            app = self._apps_by_id.get(did)
            name = app.name if app else did.removesuffix(".desktop")
            icon = app.icon if app else "application-x-executable"

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row.add_css_class("style-card")

            row_num = (idx // 4) + 1
            col_num = (idx % 4) + 1
            slot = Gtk.Label(label=f"R{row_num}·{col_num}")
            slot.add_css_class("slot-pill")

            img = make_icon_image(icon, size=30)

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
            nlbl = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=14)
            nlbl.add_css_class("heading")
            info.append(nlbl)
            if app and app.is_custom_icon:
                sub = Gtk.Label(label="Custom icon", xalign=0)
                sub.add_css_class("dim-label")
                info.append(sub)

            btn_up = Gtk.Button(label="↑", tooltip_text="Move Earlier")
            btn_up.add_css_class("mini-btn")
            btn_up.set_sensitive(idx > 0)
            btn_up.connect("clicked", lambda *_a, d=did: (self.favorites.move_up(d), self.refresh_all()))

            btn_dn = Gtk.Button(label="↓", tooltip_text="Move Later")
            btn_dn.add_css_class("mini-btn")
            btn_dn.set_sensitive(idx < total - 1)
            btn_dn.connect("clicked", lambda *_a, d=did: (self.favorites.move_down(d), self.refresh_all()))

            btn_top = Gtk.Button(label="⤒", tooltip_text="Move to Top")
            btn_top.add_css_class("mini-btn")
            btn_top.set_sensitive(idx > 0)
            btn_top.connect("clicked", lambda *_a, d=did: (self.favorites.move_to_index(d, 0), self.refresh_all()))

            btn_rm = Gtk.Button(label="×", tooltip_text="Remove from Favorites")
            btn_rm.add_css_class("mini-btn")
            btn_rm.connect("clicked", lambda *_a, d=did: (self.favorites.remove_favorite(d), self.refresh_all()))

            # GTK4 Drag-and-Drop Reordering
            drag = Gtk.DragSource.new()
            drag.set_actions(Gdk.DragAction.MOVE)
            drag.connect("prepare", lambda _s, _x, _y, d=did: Gdk.ContentProvider.new_for_value(d))
            row.add_controller(drag)

            drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
            drop.connect(
                "drop",
                lambda _dt, val, _x, _y, target_idx=idx: (
                    self.favorites.move_to_index(str(val), target_idx),
                    self.refresh_all(),
                    True,
                )[2],
            )
            row.add_controller(drop)

            for w in (slot, img, info, btn_up, btn_dn, btn_top, btn_rm):
                row.append(w)
            self.fav_list.append(row)

    def _on_icon_filter_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if self._suppress_filter:
            return
        if not btn.get_active():
            if self._icon_filter == key:
                self._suppress_filter = True
                btn.set_active(True)
                self._suppress_filter = False
            return
        self._suppress_filter = True
        for k, b in self._icon_filter_btns.items():
            b.set_active(k == key)
        self._suppress_filter = False
        self._icon_filter = key
        self._render_icons_list()

    def _render_icons_list(self) -> None:
        _clear_box(self.icons_list)
        q = self.icon_search.get_text().strip().lower()
        apps = [a for a in self._apps_by_id.values() if (not a.no_display or a.is_favorite)]

        if self._icon_filter == "favorites":
            favs = self.favorites.get_favorites()
            order = {did: i for i, did in enumerate(favs)}
            apps = [a for a in apps if a.desktop_id in order]
            apps.sort(key=lambda a: order[a.desktop_id])
        elif self._icon_filter == "custom":
            apps = [a for a in apps if a.is_custom_icon]
            apps.sort(key=lambda a: a.name.lower())
        else:
            apps.sort(key=lambda a: a.name.lower())

        if q:
            apps = [a for a in apps if q in a.name.lower() or q in a.desktop_id.lower()]

        if not apps:
            empty = Gtk.Label(label="No matching apps found.", xalign=0, wrap=True)
            empty.add_css_class("dim-label")
            self.icons_list.append(empty)
            return

        for app in apps:
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            card.add_css_class("style-card")
            card.append(make_icon_image(app.icon, size=38))

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            nl = Gtk.Label(label=app.name, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18)
            nl.add_css_class("heading")
            col.append(nl)

            sub_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            if app.is_custom_icon:
                cp = Gtk.Label(label="CUSTOM")
                cp.add_css_class("custom-pill")
                sub_row.append(cp)
            dl = Gtk.Label(label=app.desktop_id.removesuffix(".desktop"), xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18)
            dl.add_css_class("dim-label")
            sub_row.append(dl)
            col.append(sub_row)
            card.append(col)

            ebtn = Gtk.Button(label="Edit Icon")
            ebtn.add_css_class("chip-btn")
            ebtn.connect("clicked", lambda *_a, a=app: self.open_edit_icon_dialog(a))
            card.append(ebtn)
            self.icons_list.append(card)

    def _render_wallpapers(self) -> None:
        _clear_grid(self.wallpaper_grid)
        active = get_active_wallpaper()
        walls = list_wallpapers()
        for idx, wp in enumerate(walls):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("wallpaper-card")
            if active and (active == str(wp) or Path(active).name == wp.name):
                card.add_css_class("wallpaper-active")

            pic = Gtk.Picture.new_for_filename(str(wp))
            pic.set_content_fit(Gtk.ContentFit.COVER)
            pic.set_size_request(-1, 90)
            card.append(pic)

            btn = Gtk.Button(label=wp.stem.replace("pinephone-", ""))
            btn.add_css_class("chip-btn")
            btn.connect("clicked", lambda *_a, p=wp: self._apply_wallpaper(p))
            card.append(btn)
            self.wallpaper_grid.attach(card, idx % 2, idx // 2, 1, 1)

    def _apply_wallpaper(self, path: Path) -> None:
        set_wallpaper(path)
        self._render_wallpapers()
        self.toast_overlay.add_toast(Adw.Toast(title=f"Wallpaper set: {path.name}"))

    # ------------------------------------------------------------------
    # Dialogs
    # ------------------------------------------------------------------
    def open_add_favorite_dialog(self) -> None:
        fav_set = set(self.favorites.get_favorites())
        candidates = [
            a
            for a in self._apps_by_id.values()
            if not a.no_display and a.desktop_id not in fav_set
        ]
        candidates.sort(key=lambda a: a.name.lower())

        dlg = Adw.Dialog(title="Add App to Home Favorites")
        dlg.set_content_width(340)
        dlg.set_content_height(500)

        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)
        search = Gtk.SearchEntry(placeholder_text="Filter installed apps…")
        vbox.append(search)

        lbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(lbox)
        vbox.append(scr)

        def populate() -> None:
            _clear_box(lbox)
            q = search.get_text().strip().lower()
            shown = [c for c in candidates if not q or q in c.name.lower() or q in c.desktop_id.lower()]
            if not shown:
                lbl = Gtk.Label(label="All matching apps are already in Favorites.", xalign=0, wrap=True)
                lbl.add_css_class("dim-label")
                lbox.append(lbl)
                return
            for app in shown:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.add_css_class("style-card")
                row.append(make_icon_image(app.icon, size=30))
                nl = Gtk.Label(label=app.name, xalign=0, hexpand=True, wrap=True)
                row.append(nl)
                ab = Gtk.Button(label="Pin")
                ab.add_css_class("suggested-action")
                ab.add_css_class("chip-btn")
                ab.connect("clicked", lambda *_a, d=app.desktop_id: (self.favorites.add_favorite(d), self.refresh_all(), dlg.close()))
                row.append(ab)
                lbox.append(row)

        search.connect("search-changed", lambda *_: populate())
        populate()
        tv.set_content(vbox)
        dlg.set_child(tv)
        dlg.present(self)

    def open_edit_icon_dialog(self, app: DesktopApp) -> None:
        dlg = Adw.Dialog(title=f"Icon: {app.name}")
        dlg.set_content_width(340)
        dlg.set_content_height(560)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        reset_btn = Gtk.Button(label="Reset")
        reset_btn.add_css_class("destructive-action")
        reset_btn.set_sensitive(self.icons.has_override(app.desktop_id))
        hb.pack_end(reset_btn)
        tv.add_top_bar(hb)

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)

        # Current Icon Header Card
        top_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        top_card.add_css_class("style-card")
        preview_box = Gtk.Box()
        preview_img = make_icon_image(app.icon, size=56)
        preview_box.append(preview_img)
        top_card.append(preview_box)
        meta_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        nl = Gtk.Label(label=app.name, xalign=0, wrap=True)
        nl.add_css_class("heading")
        dl = Gtk.Label(label=app.desktop_id, xalign=0, wrap=True)
        dl.add_css_class("dim-label")
        meta_col.append(nl)
        meta_col.append(dl)
        top_card.append(meta_col)
        body.append(top_card)

        def on_reset(*_args) -> None:
            if self.icons.reset_icon(app.desktop_id):
                self.refresh_all()
                dlg.close()
                self.toast_overlay.add_toast(Adw.Toast(title=f"Restored original icon for {app.name}"))

        reset_btn.connect("clicked", on_reset)

        # Option 1: Image File Picker
        file_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        file_card.add_css_class("style-card")
        fh = Gtk.Label(label="1. Choose Custom Image (.svg / .png / .jpg)", xalign=0, wrap=True)
        fh.add_css_class("heading")
        file_btn = Gtk.Button(label="Browse Image File…")
        file_btn.add_css_class("chip-btn")

        def on_pick_file(*_args) -> None:
            fd = Gtk.FileDialog(title="Select App Icon Image")
            flt = Gtk.FileFilter()
            flt.set_name("Icon Images (SVG, PNG, JPG, WebP)")
            for pat in ("*.svg", "*.png", "*.jpg", "*.jpeg", "*.webp"):
                flt.add_pattern(pat)
            store = Gio.ListStore.new(Gtk.FileFilter)
            store.append(flt)
            fd.set_filters(store)

            def done(_dialog, res) -> None:
                try:
                    gf = fd.open_finish(res)
                except Exception:
                    return
                if gf is not None and gf.get_path():
                    self.icons.apply_image_icon(app.desktop_id, Path(gf.get_path()))
                    self.refresh_all()
                    dlg.close()
                    self.toast_overlay.add_toast(Adw.Toast(title=f"Applied image icon to {app.name}"))

            fd.open(self, None, done)

        file_btn.connect("clicked", on_pick_file)
        file_card.append(fh)
        file_card.append(file_btn)
        body.append(file_card)

        # Option 2: Built-in SVG Icon Studio
        studio = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        studio.add_css_class("style-card")
        sh = Gtk.Label(label="2. Custom SVG Icon Studio", xalign=0)
        sh.add_css_class("heading")
        studio.append(sh)

        glyph_ids = list(ICON_GLYPHS.keys())
        pal_ids = list(ICON_PALETTES.keys())
        shape_ids = list(ICON_SHAPES.keys())

        g_dd = Gtk.DropDown.new_from_strings([ICON_GLYPHS[k][0] for k in glyph_ids])
        p_dd = Gtk.DropDown.new_from_strings([ICON_PALETTES[k][0] for k in pal_ids])
        s_dd = Gtk.DropDown.new_from_strings([ICON_SHAPES[k][0] for k in shape_ids])

        svg_preview = Gtk.Image()
        svg_preview.set_pixel_size(56)

        def update_svg_preview(*_args) -> None:
            gid = glyph_ids[g_dd.get_selected()]
            pid = pal_ids[p_dd.get_selected()]
            sid = shape_ids[s_dd.get_selected()]
            svg = generate_custom_svg(gid, pid, shape=sid)
            try:
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(svg.encode("utf-8")))
                svg_preview.set_from_paintable(tex)
            except Exception:
                pass

        for dd in (g_dd, p_dd, s_dd):
            dd.connect("notify::selected", update_svg_preview)
        update_svg_preview()

        studio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        studio_row.append(svg_preview)
        dd_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        dd_col.append(g_dd)
        dd_col.append(p_dd)
        dd_col.append(s_dd)
        studio_row.append(dd_col)
        studio.append(studio_row)

        apply_svg_btn = Gtk.Button(label="Apply Generated SVG Icon")
        apply_svg_btn.add_css_class("suggested-action")
        apply_svg_btn.add_css_class("chip-btn")
        apply_svg_btn.connect(
            "clicked",
            lambda *_: (
                self.icons.apply_generated_svg_icon(
                    app.desktop_id,
                    glyph_id=glyph_ids[g_dd.get_selected()],
                    palette_id=pal_ids[p_dd.get_selected()],
                    shape=shape_ids[s_dd.get_selected()],
                ),
                self.refresh_all(),
                dlg.close(),
                self.toast_overlay.add_toast(Adw.Toast(title=f"Generated custom SVG for {app.name}")),
            ),
        )
        studio.append(apply_svg_btn)
        body.append(studio)

        # Option 3: Installed System / App Icons Browser
        sys_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sys_card.add_css_class("style-card")
        syh = Gtk.Label(label="3. Installed System Icon Name", xalign=0)
        syh.add_css_class("heading")
        sys_card.append(syh)

        isearch = Gtk.SearchEntry(placeholder_text="Search system icons (e.g. terminal, phone)…")
        sys_card.append(isearch)
        sys_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        all_names = list_installed_icon_names()

        def fill_sys_icons() -> None:
            _clear_box(sys_list)
            q = isearch.get_text().strip().lower()
            matches = [n for n in all_names if not q or q in n.lower()][:24]
            for iname in matches:
                r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                r.append(make_icon_image(iname, size=24))
                il = Gtk.Label(label=iname, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18)
                ab = Gtk.Button(label="Use")
                ab.add_css_class("chip-btn")
                ab.connect(
                    "clicked",
                    lambda *_a, n=iname: (
                        self.icons.apply_named_icon(app.desktop_id, n),
                        self.refresh_all(),
                        dlg.close(),
                        self.toast_overlay.add_toast(Adw.Toast(title=f"Set icon '{n}' for {app.name}")),
                    ),
                )
                r.append(il)
                r.append(ab)
                sys_list.append(r)

        isearch.connect("search-changed", lambda *_: fill_sys_icons())
        fill_sys_icons()
        sys_card.append(sys_list)
        body.append(sys_card)

        scr.set_child(body)
        tv.set_content(scr)
        dlg.set_child(tv)
        dlg.present(self)


class PineStyleApp(Adw.Application):
    """Single-instance GTK4/Libadwaita PineStyle application."""

    def __init__(
        self,
        *,
        catalog: Optional[DesktopCatalog] = None,
        favorites: Optional[FavoritesManager] = None,
        icons: Optional[IconOverrideManager] = None,
    ) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._catalog = catalog
        self._favorites = favorites
        self._icons = icons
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
            win = PineStyleWindow(
                self,
                catalog=self._catalog,
                favorites=self._favorites,
                icons=self._icons,
            )
        win.present()

    def quit_cleanly(self) -> None:
        self.quit()

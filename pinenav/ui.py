"""Main GTK4 + Libadwaita navigation window for PineNav."""

from __future__ import annotations

import threading
from typing import Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from . import APP_NAME
from .gps import GPSFix, LocationProvider
from .map_view import MapView
from .offline_dialog import OfflineMapsDialog
from .routing import (
    NavigationProgress,
    NavigationTracker,
    Route,
    SearchResult,
    compute_route,
    format_distance,
    format_duration,
    reverse_geocode,
    search_places,
)
from .tiles import OfflineFirstTileSource, RegionDownloader, TileStore


def _maneuver_icon(mtype: str, modifier: str) -> str:
    mod = modifier.lower()
    if mtype == "arrive":
        return "mark-location-symbolic"
    if mtype in ("roundabout", "rotary", "exit roundabout"):
        return "view-refresh-symbolic"
    if "left" in mod:
        return "go-previous-symbolic"
    if "right" in mod:
        return "go-next-symbolic"
    return "go-up-symbolic"


class PineNavWindow(Adw.ApplicationWindow):
    """Responsive mobile-first navigation window supporting portrait & landscape Phosh layouts."""

    def __init__(self, app: Adw.Application, start_offline: bool = False) -> None:
        super().__init__(application=app)
        self.set_title(APP_NAME)
        self.set_default_size(360, 720)
        self.set_size_request(320, 320)

        self.tile_store = TileStore()
        saved_offline = self.tile_store.get_setting("offline_mode", "0") == "1"
        self.offline_mode: bool = start_offline or saved_offline
        self.show_regions: bool = self.tile_store.get_setting("show_regions", "1") == "1"
        self.travel_mode: str = self.tile_store.get_setting("travel_mode", "driving") or "driving"
        if self.travel_mode not in ("driving", "bike", "foot"):
            self.travel_mode = "driving"

        self.tile_source = OfflineFirstTileSource(self.tile_store, offline_mode=self.offline_mode)
        self.downloader = RegionDownloader(self.tile_store)
        self.location_provider = LocationProvider(
            on_status_change=self._on_gps_status,
            on_sat_update=self._on_sat_status,
        )

        self._current_fix: Optional[GPSFix] = None
        self._sat_counts: tuple[int, int, int] = (0, 0, 0)
        self._follow_gps: bool = True
        self._centered_on_first_fix: bool = False
        self._dest_lat: Optional[float] = None
        self._dest_lon: Optional[float] = None
        self._dest_name: str = ""
        self._dest_subtitle: str = ""
        self._route: Optional[Route] = None
        self._navigating: bool = False
        self._tracker: Optional[NavigationTracker] = None
        self._route_seq: int = 0
        self._search_seq: int = 0
        self._search_results: list[SearchResult] = []
        self._is_landscape: bool = False
        self._toast_timer_id: Optional[int] = None
        self._orient_timer_id: Optional[int] = None
        self._cleaned_up: bool = False

        self._build_ui()
        self._restore_viewport()
        self._refresh_offline_ui()
        self._sync_regions_overlay()

        # Monitor layout aspect ratio so portrait (360x720) and landscape (720x360) stay crisp
        self.connect("notify::default-width", lambda *_a: self._update_orientation())
        self.connect("notify::default-height", lambda *_a: self._update_orientation())
        self._orient_timer_id = GLib.timeout_add(300, self._poll_size_orientation)

        self.connect("close-request", self._on_close_request)
        self.location_provider.start()

    def _build_ui(self) -> None:
        self.overlay = Gtk.Overlay()
        self.set_content(self.overlay)

        self.map_view = MapView(
            tile_source=self.tile_source,
            on_map_pick=self._on_map_pick,
            on_user_pan=self._on_user_pan,
        )
        self.overlay.set_child(self.map_view)

        # ---- Top Overlay: Search bar OR Active Navigation Turn Banner ----
        self.top_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.top_box.set_halign(Gtk.Align.FILL)
        self.top_box.set_valign(Gtk.Align.START)
        self.top_box.set_margin_top(10)
        self.top_box.set_margin_start(10)
        self.top_box.set_margin_end(10)

        # Search card
        self.search_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.search_card.add_css_class("hud-card")

        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Search OpenStreetMap or lat, lon...")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect("activate", self._on_search_activate)
        self.search_entry.connect("search-changed", self._on_search_changed)
        search_row.append(self.search_entry)

        self.search_go_btn = Gtk.Button(icon_name="system-search-symbolic")
        self.search_go_btn.add_css_class("flat")
        self.search_go_btn.set_tooltip_text("Search")
        self.search_go_btn.connect("clicked", self._on_search_activate)
        search_row.append(self.search_go_btn)
        self.search_card.append(search_row)

        self.results_scroll = Gtk.ScrolledWindow()
        self.results_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.results_scroll.set_max_content_height(210)
        self.results_scroll.set_propagate_natural_height(True)
        self.results_scroll.set_visible(False)

        self.results_list = Gtk.ListBox()
        self.results_list.add_css_class("search-results-list")
        self.results_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.results_list.connect("row-activated", self._on_result_selected)
        self.results_scroll.set_child(self.results_list)
        self.search_card.append(self.results_scroll)
        self.top_box.append(self.search_card)

        # Turn-by-turn navigation banner (shown while navigating)
        self.nav_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.nav_banner.add_css_class("nav-banner")
        self.nav_banner.set_visible(False)

        self.nav_icon = Gtk.Image.new_from_icon_name("go-up-symbolic")
        self.nav_icon.set_pixel_size(34)
        self.nav_banner.append(self.nav_icon)

        nav_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        nav_text_box.set_hexpand(True)
        self.nav_dist_label = Gtk.Label(label="--", xalign=0.0)
        self.nav_dist_label.add_css_class("nav-distance")
        self.nav_instr_label = Gtk.Label(label="Follow route", xalign=0.0)
        self.nav_instr_label.add_css_class("nav-instruction")
        self.nav_instr_label.set_wrap(True)
        self.nav_next_label = Gtk.Label(label="", xalign=0.0)
        self.nav_next_label.add_css_class("nav-sub")
        self.nav_next_label.set_ellipsize(3)
        nav_text_box.append(self.nav_dist_label)
        nav_text_box.append(self.nav_instr_label)
        nav_text_box.append(self.nav_next_label)
        self.nav_banner.append(nav_text_box)
        self.top_box.append(self.nav_banner)

        # Inline toast notification pill
        self.toast_label = Gtk.Label(label="")
        self.toast_label.add_css_class("hud-pill")
        self.toast_label.add_css_class("caption")
        self.toast_label.set_halign(Gtk.Align.CENTER)
        self.toast_label.set_visible(False)
        self.top_box.append(self.toast_label)

        self.overlay.add_overlay(self.top_box)

        # ---- Right-Side Floating Map Controls ----
        self.ctrl_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.ctrl_stack.add_css_class("map-ctrl-stack")
        self.ctrl_stack.set_halign(Gtk.Align.END)
        self.ctrl_stack.set_valign(Gtk.Align.CENTER)
        self.ctrl_stack.set_margin_end(10)

        self.offline_btn = Gtk.Button(icon_name="network-offline-symbolic")
        self.offline_btn.add_css_class("flat")
        self.offline_btn.add_css_class("map-ctrl-btn")
        self.offline_btn.set_tooltip_text("Toggle Offline Mode")
        self.offline_btn.connect("clicked", self._on_toggle_offline_btn)

        self.offline_mgr_btn = Gtk.Button(icon_name="folder-download-symbolic")
        self.offline_mgr_btn.add_css_class("flat")
        self.offline_mgr_btn.add_css_class("map-ctrl-btn")
        self.offline_mgr_btn.set_tooltip_text("Offline Maps Manager")
        self.offline_mgr_btn.connect("clicked", self._on_open_offline_dialog)

        self.gps_btn = Gtk.Button(icon_name="find-location-symbolic")
        self.gps_btn.add_css_class("flat")
        self.gps_btn.add_css_class("map-ctrl-btn")
        self.gps_btn.set_tooltip_text("Center & follow GPS")
        self.gps_btn.connect("clicked", self._on_gps_center_clicked)

        self.zoom_in_btn = Gtk.Button(icon_name="zoom-in-symbolic")
        self.zoom_in_btn.add_css_class("flat")
        self.zoom_in_btn.add_css_class("map-ctrl-btn")
        self.zoom_in_btn.set_tooltip_text("Zoom in")
        self.zoom_in_btn.connect("clicked", lambda _b: self.map_view.zoom_in())

        self.zoom_out_btn = Gtk.Button(icon_name="zoom-out-symbolic")
        self.zoom_out_btn.add_css_class("flat")
        self.zoom_out_btn.add_css_class("map-ctrl-btn")
        self.zoom_out_btn.set_tooltip_text("Zoom out")
        self.zoom_out_btn.connect("clicked", lambda _b: self.map_view.zoom_out())

        for w in (
            self.offline_btn,
            self.offline_mgr_btn,
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            self.gps_btn,
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            self.zoom_in_btn,
            self.zoom_out_btn,
        ):
            self.ctrl_stack.append(w)

        self.overlay.add_overlay(self.ctrl_stack)

        # ---- Bottom Floating Panel (GPS status pill / Route card / Active nav footer) ----
        self.bottom_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.bottom_box.set_halign(Gtk.Align.FILL)
        self.bottom_box.set_valign(Gtk.Align.END)
        self.bottom_box.set_margin_bottom(32)
        self.bottom_box.set_margin_start(10)
        self.bottom_box.set_margin_end(10)

        # Idle GPS status pill
        self.idle_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.idle_pill.add_css_class("hud-pill")
        self.idle_pill.set_halign(Gtk.Align.CENTER)

        self.gps_status_label = Gtk.Label(label="GPS: Searching...")
        self.gps_status_label.add_css_class("caption")
        self.gps_status_label.add_css_class("gps-badge-searching")
        self.idle_pill.append(self.gps_status_label)

        self.offline_pill_label = Gtk.Label(label="• Offline")
        self.offline_pill_label.add_css_class("caption")
        self.offline_pill_label.set_visible(False)
        self.idle_pill.append(self.offline_pill_label)

        self.hint_label = Gtk.Label(label="• Long-press map to navigate")
        self.hint_label.add_css_class("caption")
        self.hint_label.add_css_class("dim-label")
        self.idle_pill.append(self.hint_label)
        self.bottom_box.append(self.idle_pill)

        # Route / Navigation card
        self.route_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.route_card.add_css_class("hud-card")
        self.route_card.set_visible(False)

        header_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dest_txt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        dest_txt_box.set_hexpand(True)
        self.dest_title_label = Gtk.Label(label="", xalign=0.0)
        self.dest_title_label.add_css_class("heading")
        self.dest_title_label.set_ellipsize(3)
        self.route_meta_label = Gtk.Label(label="", xalign=0.0)
        self.route_meta_label.add_css_class("caption")
        self.route_meta_label.add_css_class("dim-label")
        self.route_meta_label.set_ellipsize(3)
        dest_txt_box.append(self.dest_title_label)
        dest_txt_box.append(self.route_meta_label)
        header_row.append(dest_txt_box)

        self.save_place_btn = Gtk.Button(icon_name="starred-symbolic")
        self.save_place_btn.add_css_class("flat")
        self.save_place_btn.set_tooltip_text("Save place for offline search")
        self.save_place_btn.connect("clicked", self._on_save_place_clicked)
        header_row.append(self.save_place_btn)

        self.clear_dest_btn = Gtk.Button(icon_name="window-close-symbolic")
        self.clear_dest_btn.add_css_class("flat")
        self.clear_dest_btn.set_tooltip_text("Clear destination")
        self.clear_dest_btn.connect("clicked", lambda _b: self.clear_navigation())
        header_row.append(self.clear_dest_btn)
        self.route_card.append(header_row)

        actions_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self.mode_buttons: dict[str, Gtk.Button] = {}
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for key, label in (("driving", "Car"), ("bike", "Bike"), ("foot", "Walk")):
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            btn.add_css_class("mode-btn")
            btn.connect("clicked", lambda _b, m=key: self._set_travel_mode(m))
            mode_box.append(btn)
            self.mode_buttons[key] = btn
        self._sync_mode_buttons()
        actions_row.append(mode_box)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        actions_row.append(spacer)

        self.overview_btn = Gtk.Button(label="Overview")
        self.overview_btn.add_css_class("pill")
        self.overview_btn.set_visible(False)
        self.overview_btn.connect("clicked", self._on_overview_clicked)
        actions_row.append(self.overview_btn)

        self.start_nav_btn = Gtk.Button(label="Start")
        self.start_nav_btn.add_css_class("suggested-action")
        self.start_nav_btn.add_css_class("pill")
        self.start_nav_btn.connect("clicked", self._on_start_stop_nav)
        actions_row.append(self.start_nav_btn)

        self.route_card.append(actions_row)
        self.bottom_box.append(self.route_card)

        self.overlay.add_overlay(self.bottom_box)

    def _restore_viewport(self) -> None:
        try:
            lat = float(self.tile_store.get_setting("last_lat", "51.5890") or 51.5890)
            lon = float(self.tile_store.get_setting("last_lon", "-1.4260") or -1.4260)
            zoom = float(self.tile_store.get_setting("last_zoom", "13") or 13)
        except Exception:
            lat, lon, zoom = 51.5890, -1.4260, 13.0
        self.map_view.set_center(lat, lon, zoom=zoom, animate=False)

    def _poll_size_orientation(self) -> bool:
        if not self.get_realized():
            return True
        self._update_orientation()
        return True

    def _update_orientation(self) -> None:
        w = self.get_width() or self.get_default_size()[0]
        h = self.get_height() or self.get_default_size()[1]
        landscape = w > h and w > 0 and h > 0
        if landscape != self._is_landscape:
            self._is_landscape = landscape
            if landscape:
                self.add_css_class("landscape")
                self.bottom_box.set_margin_bottom(14)
                self.hint_label.set_visible(False)
            else:
                self.remove_css_class("landscape")
                self.bottom_box.set_margin_bottom(32)
                self.hint_label.set_visible(True)

    def _show_toast(self, text: str, duration_ms: int = 2600) -> None:
        self.toast_label.set_text(text)
        self.toast_label.set_visible(True)
        if self._toast_timer_id is not None:
            GLib.source_remove(self._toast_timer_id)
        self._toast_timer_id = GLib.timeout_add(duration_ms, self._hide_toast)

    def _hide_toast(self) -> bool:
        self.toast_label.set_visible(False)
        self._toast_timer_id = None
        return False

    def _refresh_offline_ui(self) -> None:
        if self.offline_mode:
            self.offline_btn.add_css_class("offline-active")
            self.offline_btn.set_tooltip_text("Offline Mode ON (tap to go online)")
            self.offline_pill_label.set_visible(True)
        else:
            self.offline_btn.remove_css_class("offline-active")
            self.offline_btn.set_tooltip_text("Online Mode (tap to switch to Offline)")
            self.offline_pill_label.set_visible(False)

        if self._follow_gps:
            self.gps_btn.add_css_class("follow-active")
        else:
            self.gps_btn.remove_css_class("follow-active")

    def _sync_mode_buttons(self) -> None:
        for key, btn in self.mode_buttons.items():
            if key == self.travel_mode:
                btn.add_css_class("selected")
            else:
                btn.remove_css_class("selected")

    def _sync_regions_overlay(self) -> None:
        regions = self.tile_store.list_regions()
        self.map_view.set_offline_regions(regions, visible=self.show_regions)

    # ---- GPS callbacks ----

    def _on_sat_status(self, tracking: int, in_view: int, used: int) -> None:
        def _apply() -> bool:
            self._sat_counts = (tracking, in_view, used)
            if self.location_provider.status == "searching":
                if in_view > 0:
                    self.gps_status_label.set_text(f"GPS: Searching ({tracking}/{in_view} sats)")
                else:
                    self.gps_status_label.set_text("GPS: Searching...")
            return False

        GLib.idle_add(_apply)

    def _on_gps_status(self, status: str, fix: Optional[GPSFix]) -> None:
        def _apply() -> bool:
            for cls in ("gps-badge-fix", "gps-badge-searching", "gps-badge-error"):
                self.gps_status_label.remove_css_class(cls)

            if status == "fix" and fix is not None:
                self._current_fix = fix
                acc_txt = f" ±{round(fix.accuracy)}m" if fix.accuracy is not None else ""
                sat_n = fix.satellites_used or self._sat_counts[2] or self._sat_counts[0]
                sat_txt = f" ({sat_n} sats)" if sat_n > 0 else ""
                spd_txt = ""
                if fix.speed_mps is not None and fix.speed_mps >= 0.4:
                    spd_txt = f" • {round(fix.speed_mps * 3.6)} km/h"
                self.gps_status_label.set_text(f"GPS{acc_txt}{sat_txt}{spd_txt}")
                self.gps_status_label.add_css_class("gps-badge-fix")
                self.map_view.update_gps(fix, stale=False)

                if self._follow_gps:
                    zoom = 16.0 if not self._centered_on_first_fix else None
                    self._centered_on_first_fix = True
                    self.map_view.set_center(fix.latitude, fix.longitude, zoom=zoom, animate=True)

                if self._navigating and self._tracker is not None:
                    prog = self._tracker.update(fix.latitude, fix.longitude)
                    self._render_nav_progress(prog)
            elif status == "searching":
                tracking, in_view, _ = self._sat_counts
                if in_view > 0:
                    self.gps_status_label.set_text(f"GPS: Searching ({tracking}/{in_view} sats)")
                else:
                    self.gps_status_label.set_text("GPS: Searching...")
                self.gps_status_label.add_css_class("gps-badge-searching")
                if self._current_fix is not None:
                    self.map_view.update_gps(self._current_fix, stale=True)
            elif status == "error":
                self.gps_status_label.set_text("GPS unavailable")
                self.gps_status_label.add_css_class("gps-badge-error")
            else:
                self.gps_status_label.set_text("GPS off")
                self.gps_status_label.add_css_class("gps-badge-searching")
            return False

        GLib.idle_add(_apply)

    def _on_user_pan(self) -> None:
        if self._follow_gps:
            self._follow_gps = False
            self._refresh_offline_ui()

    def _on_gps_center_clicked(self, _btn: Gtk.Button) -> None:
        self._follow_gps = True
        self._refresh_offline_ui()
        if self._current_fix is not None:
            _, _, cur_z = self.map_view.get_center()
            self.map_view.set_center(
                self._current_fix.latitude,
                self._current_fix.longitude,
                zoom=max(cur_z, 15.0),
                animate=True,
            )
        else:
            tracking, in_view, _ = self._sat_counts
            if in_view > 0:
                self._show_toast(f"Waiting for GPS lock ({tracking}/{in_view} sats)")
            else:
                self._show_toast("Waiting for GPS fix...")

    # ---- Offline Mode & Manager Dialog ----

    def _on_toggle_offline_btn(self, _btn: Gtk.Button) -> None:
        self._set_offline_mode(not self.offline_mode)

    def _set_offline_mode(self, offline: bool) -> None:
        self.offline_mode = offline
        self.tile_store.set_setting("offline_mode", "1" if offline else "0")
        self.map_view.set_offline_mode(offline)
        self._refresh_offline_ui()
        self._show_toast("Offline Mode enabled" if offline else "Online OSM tiles enabled")

    def _set_show_regions(self, show: bool) -> None:
        self.show_regions = show
        self.tile_store.set_setting("show_regions", "1" if show else "0")
        self._sync_regions_overlay()

    def _on_open_offline_dialog(self, _btn: Gtk.Button) -> None:
        bbox = self.map_view.get_visible_bbox()
        dlg = OfflineMapsDialog(
            tile_store=self.tile_store,
            downloader=self.downloader,
            visible_bbox=bbox,
            offline_mode=self.offline_mode,
            show_regions=self.show_regions,
            on_offline_mode_changed=self._set_offline_mode,
            on_show_regions_changed=self._set_show_regions,
            on_regions_updated=self._on_regions_updated,
            on_jump_to_region=self._on_jump_to_region,
        )
        dlg.present(self)

    def _on_regions_updated(self) -> None:
        self._sync_regions_overlay()
        self.map_view.refresh_tiles()

    def _on_jump_to_region(self, reg: dict) -> None:
        self._follow_gps = False
        self._refresh_offline_ui()
        self.map_view.fit_bbox(
            float(reg["min_lat"]),
            float(reg["max_lat"]),
            float(reg["min_lon"]),
            float(reg["max_lon"]),
        )

    # ---- Search & Map Picking ----

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if not entry.get_text().strip():
            self._clear_search_results()

    def _clear_search_results(self) -> None:
        while child := self.results_list.get_first_child():
            self.results_list.remove(child)
        self._search_results.clear()
        self.results_scroll.set_visible(False)

    def _on_search_activate(self, *_args) -> None:
        query = self.search_entry.get_text().strip()
        if not query:
            self._clear_search_results()
            return
        self._search_seq += 1
        seq = self._search_seq
        bbox = self.map_view.get_visible_bbox()
        offline = self.offline_mode

        def _worker() -> None:
            res = search_places(query, self.tile_store, offline, viewbox=bbox)

            def _apply() -> bool:
                if seq != self._search_seq:
                    return False
                self._populate_search_results(res)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _populate_search_results(self, results: list[SearchResult]) -> None:
        self._clear_search_results()
        if not results:
            self._show_toast("No matching places found")
            return
        self._search_results = results
        for idx, item in enumerate(results):
            row = Gtk.ListBoxRow()
            row.result_index = idx  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            box.add_css_class("search-result-row")

            title = Gtk.Label(
                label=f"{item.name}" + ("  [Offline]" if item.is_offline else ""),
                xalign=0.0,
            )
            title.add_css_class("heading")
            title.set_ellipsize(3)

            sub = Gtk.Label(label=item.display_name, xalign=0.0)
            sub.add_css_class("caption")
            sub.add_css_class("dim-label")
            sub.set_ellipsize(3)

            box.append(title)
            box.append(sub)
            row.set_child(box)
            self.results_list.append(row)

        self.results_scroll.set_visible(True)

    def _on_result_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        idx = getattr(row, "result_index", -1)
        if not (0 <= idx < len(self._search_results)):
            return
        res = self._search_results[idx]
        self._clear_search_results()
        self.select_destination(res.lat, res.lon, res.name, res.display_name, center_map=True)

    def _on_map_pick(self, lat: float, lon: float) -> None:
        self._clear_search_results()
        fallback = f"{lat:.5f}, {lon:.5f}"
        self.select_destination(lat, lon, fallback, "Dropped pin", center_map=False)

        if not self.offline_mode:
            target_lat, target_lon = lat, lon

            def _lookup() -> None:
                label = reverse_geocode(target_lat, target_lon, offline_mode=False)

                def _apply() -> bool:
                    if (
                        self._dest_lat == target_lat
                        and self._dest_lon == target_lon
                        and label
                        and label != fallback
                    ):
                        self._dest_name = label
                        self.dest_title_label.set_text(label)
                    return False

                GLib.idle_add(_apply)

            threading.Thread(target=_lookup, daemon=True).start()

    def _on_save_place_clicked(self, _btn: Gtk.Button) -> None:
        if self._dest_lat is None or self._dest_lon is None:
            return
        name = self._dest_name or f"{self._dest_lat:.4f}, {self._dest_lon:.4f}"
        self.tile_store.save_place(name, self._dest_lat, self._dest_lon, self._dest_subtitle)
        self._show_toast(f"Saved '{name}' for offline search")

    # ---- Routing & Turn-by-Turn Navigation ----

    def select_destination(
        self,
        lat: float,
        lon: float,
        name: str,
        subtitle: str = "",
        center_map: bool = True,
    ) -> None:
        """Set destination marker, frame/center map, and calculate a route."""
        self._navigating = False
        self._tracker = None
        self._dest_lat = lat
        self._dest_lon = lon
        self._dest_name = name
        self._dest_subtitle = subtitle

        self.map_view.set_destination(lat, lon)
        if center_map:
            self._follow_gps = False
            self._refresh_offline_ui()
            _, _, cur_z = self.map_view.get_center()
            self.map_view.set_center(lat, lon, zoom=max(cur_z, 14.0), animate=True)

        self.dest_title_label.set_text(name)
        self.route_meta_label.set_text("Calculating route...")
        self.idle_pill.set_visible(False)
        self.route_card.set_visible(True)
        self.nav_banner.set_visible(False)
        self.search_card.set_visible(True)
        self.overview_btn.set_visible(False)
        self.start_nav_btn.set_label("Start")
        self.start_nav_btn.remove_css_class("destructive-action")
        self.start_nav_btn.add_css_class("suggested-action")
        self._request_route()

    def _set_travel_mode(self, mode: str) -> None:
        if mode == self.travel_mode:
            return
        self.travel_mode = mode
        self.tile_store.set_setting("travel_mode", mode)
        self._sync_mode_buttons()
        if self._dest_lat is not None and self._dest_lon is not None:
            self.route_meta_label.set_text("Recalculating route...")
            self._request_route()

    def _route_origin(self) -> tuple[float, float, bool]:
        """Return (lat, lon, has_real_gps) for routing start point."""
        if self._current_fix is not None:
            return self._current_fix.latitude, self._current_fix.longitude, True
        clat, clon, _ = self.map_view.get_center()
        return clat, clon, False

    def _request_route(self) -> None:
        if self._dest_lat is None or self._dest_lon is None:
            return
        self._route_seq += 1
        seq = self._route_seq
        s_lat, s_lon, has_gps = self._route_origin()
        e_lat, e_lon = self._dest_lat, self._dest_lon
        mode = self.travel_mode
        offline = self.offline_mode
        dest_name = self._dest_name

        def _worker() -> None:
            route = compute_route(
                s_lat,
                s_lon,
                e_lat,
                e_lon,
                mode,
                self.tile_store,
                offline,
                dest_name=dest_name,
            )

            def _apply() -> bool:
                if seq != self._route_seq:
                    return False
                self._apply_route(route, used_map_center=not has_gps)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_route(self, route: Route, used_map_center: bool = False) -> None:
        self._route = route
        self.map_view.set_route(route)
        dist_txt = format_distance(route.distance_m)
        dur_txt = format_duration(route.duration_s)
        origin_note = " (from map center; waiting for GPS)" if used_map_center else ""
        if route.is_offline_direct:
            self.route_meta_label.set_text(f"{dist_txt} • ~{dur_txt} • Offline direct{origin_note}")
        else:
            via = f" via {route.summary}" if route.summary else ""
            self.route_meta_label.set_text(f"{dist_txt} • {dur_txt}{via}{origin_note}")

        if route.coordinates and not self._navigating:
            lats = [c[0] for c in route.coordinates]
            lons = [c[1] for c in route.coordinates]
            self._follow_gps = False
            self._refresh_offline_ui()
            self.map_view.fit_bbox(min(lats), max(lats), min(lons), max(lons))

    def _on_overview_clicked(self, _btn: Gtk.Button) -> None:
        if self._route and self._route.coordinates:
            lats = [c[0] for c in self._route.coordinates]
            lons = [c[1] for c in self._route.coordinates]
            self._follow_gps = False
            self._refresh_offline_ui()
            self.map_view.fit_bbox(min(lats), max(lats), min(lons), max(lons))

    def _on_start_stop_nav(self, _btn: Gtk.Button) -> None:
        if self._navigating:
            self._stop_nav_keeping_route()
            return
        if self._route is None:
            self._show_toast("Wait for route calculation")
            return

        self._navigating = True
        self._tracker = NavigationTracker(self._route)
        self._follow_gps = True
        self._refresh_offline_ui()

        self.search_card.set_visible(False)
        self.nav_banner.set_visible(True)
        self.overview_btn.set_visible(True)
        self.start_nav_btn.set_label("Stop")
        self.start_nav_btn.remove_css_class("suggested-action")
        self.start_nav_btn.add_css_class("destructive-action")

        if self._current_fix is not None:
            prog = self._tracker.update(self._current_fix.latitude, self._current_fix.longitude)
            self._render_nav_progress(prog)
            self.map_view.set_center(
                self._current_fix.latitude,
                self._current_fix.longitude,
                zoom=16.5,
                animate=True,
            )
        elif self._route.coordinates:
            s_lat, s_lon = self._route.coordinates[0]
            prog = self._tracker.update(s_lat, s_lon)
            self._render_nav_progress(prog)
            self.map_view.set_center(s_lat, s_lon, zoom=16.0, animate=True)

    def _render_nav_progress(self, prog: NavigationProgress) -> None:
        self.nav_banner.remove_css_class("off-route")
        self.nav_banner.remove_css_class("arrived")

        if prog.arrived:
            self.nav_banner.add_css_class("arrived")
            self.nav_icon.set_from_icon_name("mark-location-symbolic")
            self.nav_dist_label.set_text("Arrived")
            self.nav_instr_label.set_text(self._dest_name or "You have reached your destination")
            self.nav_next_label.set_text("")
            self.route_meta_label.set_text("Destination reached")
            return

        if prog.off_route:
            self.nav_banner.add_css_class("off-route")
            self.nav_next_label.set_text("Off route — return toward highlighted path")
        elif prog.next_step is not None:
            self.nav_next_label.set_text(f"Then: {prog.next_step.instruction}")
        else:
            self.nav_next_label.set_text("")

        self.nav_icon.set_from_icon_name(
            _maneuver_icon(prog.current_step.maneuver_type, prog.current_step.modifier)
        )
        self.nav_dist_label.set_text(format_distance(prog.distance_to_maneuver_m))
        self.nav_instr_label.set_text(prog.current_step.instruction)

        spd = ""
        if self._current_fix and self._current_fix.speed_mps and self._current_fix.speed_mps >= 0.4:
            spd = f" • {round(self._current_fix.speed_mps * 3.6)} km/h"
        self.route_meta_label.set_text(
            f"{format_distance(prog.remaining_distance_m)} left • "
            f"{format_duration(prog.remaining_duration_s)}{spd}"
        )

    def _stop_nav_keeping_route(self) -> None:
        self._navigating = False
        self._tracker = None
        self.nav_banner.set_visible(False)
        self.search_card.set_visible(True)
        self.overview_btn.set_visible(False)
        self.start_nav_btn.set_label("Start")
        self.start_nav_btn.remove_css_class("destructive-action")
        self.start_nav_btn.add_css_class("suggested-action")
        if self._route is not None:
            self._apply_route(self._route, used_map_center=self._current_fix is None)

    def clear_navigation(self) -> None:
        """Clear destination, route polyline, and exit navigation back to idle view."""
        self._route_seq += 1
        self._navigating = False
        self._tracker = None
        self._route = None
        self._dest_lat = None
        self._dest_lon = None
        self._dest_name = ""
        self._dest_subtitle = ""

        self.map_view.set_route(None)
        self.map_view.set_destination(None, None)
        self.nav_banner.set_visible(False)
        self.route_card.set_visible(False)
        self.overview_btn.set_visible(False)
        self.search_card.set_visible(True)
        self.idle_pill.set_visible(True)

    def cleanup(self) -> None:
        """Stop timers, background tile downloads, GPS, and SQLite cleanly."""
        if self._cleaned_up:
            return
        self._cleaned_up = True

        if self._orient_timer_id is not None:
            GLib.source_remove(self._orient_timer_id)
            self._orient_timer_id = None
        if self._toast_timer_id is not None:
            GLib.source_remove(self._toast_timer_id)
            self._toast_timer_id = None

        try:
            lat, lon, zoom = self.map_view.get_center()
            self.tile_store.set_setting("last_lat", f"{lat:.6f}")
            self.tile_store.set_setting("last_lon", f"{lon:.6f}")
            self.tile_store.set_setting("last_zoom", f"{zoom:.2f}")
        except Exception:
            pass
        self.downloader.cancel()
        self.location_provider.stop()
        self.tile_source.shutdown()
        self.tile_store.close()

    def _on_close_request(self, _win) -> bool:
        self.cleanup()
        app = self.get_application()
        if app is not None:
            if getattr(app, "window", None) is self:
                app.window = None
            GLib.idle_add(lambda: (app.quit(), False)[1])
        return False

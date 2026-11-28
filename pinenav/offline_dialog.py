"""Offline Maps Manager dialog: download visible OSM regions and manage local tile cache."""

from __future__ import annotations

import threading
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from .routing import reverse_geocode
from .tiles import (
    MAX_REGION_TILES,
    RegionDownloader,
    TileStore,
    enumerate_bbox_tiles,
    estimate_download,
)

ZOOM_PRESETS: list[tuple[str, int, int]] = [
    ("Regional Overview (Zoom 6–12)", 6, 12),
    ("City & Main Roads (Zoom 8–14)", 8, 14),
    ("Town & Streets (Zoom 10–15)", 10, 15),
    ("Neighborhood Detail (Zoom 11–16)", 11, 16),
]


def _fmt_bytes(num_bytes: int) -> str:
    mb = num_bytes / (1024.0 * 1024.0)
    if mb >= 10.0:
        return f"{mb:.1f} MB"
    if mb >= 0.1:
        return f"{mb:.2f} MB"
    kb = num_bytes / 1024.0
    return f"{kb:.0f} KB"


class OfflineMapsDialog(Adw.Dialog):
    """Dialog for toggling offline mode, downloading map areas, and managing saved regions."""

    def __init__(
        self,
        tile_store: TileStore,
        downloader: RegionDownloader,
        visible_bbox: tuple[float, float, float, float],
        offline_mode: bool,
        show_regions: bool,
        on_offline_mode_changed: Callable[[bool], None],
        on_show_regions_changed: Callable[[bool], None],
        on_regions_updated: Callable[[], None],
        on_jump_to_region: Callable[[dict], None],
    ) -> None:
        super().__init__()
        self.set_title("Offline Maps")
        self.set_content_width(420)
        self.set_content_height(600)

        self.tile_store = tile_store
        self.downloader = downloader
        self.visible_bbox = visible_bbox
        self.on_offline_mode_changed = on_offline_mode_changed
        self.on_show_regions_changed = on_show_regions_changed
        self.on_regions_updated = on_regions_updated
        self.on_jump_to_region = on_jump_to_region

        self._downloading = False
        self._last_progress_emit = 0.0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        toolbar.set_content(page)
        self.set_child(toolbar)

        # ---- Group 1: Mode & Storage ----
        mode_group = Adw.PreferencesGroup(title="Offline Settings &amp; Storage")
        page.add(mode_group)

        self.offline_switch = Adw.SwitchRow(
            title="Offline Mode",
            subtitle="Load maps strictly from downloaded local storage",
        )
        self.offline_switch.set_active(offline_mode)
        self.offline_switch.connect("notify::active", self._on_offline_toggled)
        mode_group.add(self.offline_switch)

        self.show_regions_switch = Adw.SwitchRow(
            title="Show Downloaded Areas",
            subtitle="Highlight saved offline regions on the map",
        )
        self.show_regions_switch.set_active(show_regions)
        self.show_regions_switch.connect("notify::active", self._on_show_regions_toggled)
        mode_group.add(self.show_regions_switch)

        self.storage_row = Adw.ActionRow(title="Local Tile Cache", subtitle="Loading...")
        self.clear_cache_btn = Gtk.Button(label="Prune Extra")
        self.clear_cache_btn.set_valign(Gtk.Align.CENTER)
        self.clear_cache_btn.set_tooltip_text("Delete cached tiles outside saved offline regions")
        self.clear_cache_btn.connect("clicked", self._on_clear_extra)
        self.storage_row.add_suffix(self.clear_cache_btn)
        mode_group.add(self.storage_row)

        # ---- Group 2: Download Current Area ----
        self.dl_group = Adw.PreferencesGroup(
            title="Download Current Map View",
            description="Saves OpenStreetMap tiles for the area currently shown on screen.",
        )
        page.add(self.dl_group)

        min_lat, max_lat, min_lon, max_lon = visible_bbox
        c_lat = (min_lat + max_lat) / 2.0
        c_lon = (min_lon + max_lon) / 2.0

        self.name_row = Adw.EntryRow(title="Region Name")
        self.name_row.set_text(f"Area {c_lat:.2f}, {c_lon:.2f}")
        self.dl_group.add(self.name_row)

        preset_model = Gtk.StringList.new([p[0] for p in ZOOM_PRESETS])
        self.detail_row = Adw.ComboRow(title="Detail Level", model=preset_model)
        self.detail_row.set_selected(2)  # Town & Streets (10-15)
        self.detail_row.connect("notify::selected", lambda *_a: self._update_estimate())
        self.dl_group.add(self.detail_row)

        self.estimate_row = Adw.ActionRow(title="Estimated Download", subtitle="")
        self.dl_group.add(self.estimate_row)

        dl_controls_row = Adw.ActionRow()
        ctrl_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ctrl_box.set_margin_top(6)
        ctrl_box.set_margin_bottom(6)
        ctrl_box.set_hexpand(True)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.download_btn = Gtk.Button(label="Download Area")
        self.download_btn.add_css_class("suggested-action")
        self.download_btn.add_css_class("pill")
        self.download_btn.set_hexpand(True)
        self.download_btn.connect("clicked", self._on_download_clicked)

        self.cancel_btn = Gtk.Button(label="Cancel")
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.add_css_class("pill")
        self.cancel_btn.set_visible(False)
        self.cancel_btn.connect("clicked", self._on_cancel_clicked)

        btn_box.append(self.download_btn)
        btn_box.append(self.cancel_btn)
        ctrl_box.append(btn_box)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(True)
        self.progress_bar.set_visible(False)
        ctrl_box.append(self.progress_bar)

        self.dl_status_label = Gtk.Label(label="", xalign=0.0)
        self.dl_status_label.add_css_class("caption")
        self.dl_status_label.add_css_class("dim-label")
        self.dl_status_label.set_wrap(True)
        self.dl_status_label.set_visible(False)
        ctrl_box.append(self.dl_status_label)

        dl_controls_row.set_child(ctrl_box)
        self.dl_group.add(dl_controls_row)

        # ---- Group 3: Saved Offline Regions ----
        self.regions_group = Adw.PreferencesGroup(title="Downloaded Regions")
        page.add(self.regions_group)
        self._region_rows: list[Gtk.Widget] = []

        self._refresh_stats()
        self._update_estimate()
        self._refresh_regions_list()

        # Pre-fill friendly region name asynchronously when online
        if not offline_mode:
            threading.Thread(
                target=self._lookup_area_name,
                args=(c_lat, c_lon),
                daemon=True,
            ).start()

        self.connect("closed", self._on_closed)

    def _lookup_area_name(self, lat: float, lon: float) -> None:
        label = reverse_geocode(lat, lon, offline_mode=False)
        if label and "," in label:
            def _apply() -> bool:
                cur = self.name_row.get_text().strip()
                if cur.startswith("Area "):
                    self.name_row.set_text(label)
                return False

            GLib.idle_add(_apply)

    def _on_closed(self, _dlg) -> None:
        if self.downloader.is_running:
            self.downloader.cancel()

    def _on_offline_toggled(self, switch: Adw.SwitchRow, _pspec) -> None:
        active = bool(switch.get_active())
        self.on_offline_mode_changed(active)
        self._update_estimate()

    def _on_show_regions_toggled(self, switch: Adw.SwitchRow, _pspec) -> None:
        self.on_show_regions_changed(bool(switch.get_active()))

    def _on_clear_extra(self, _btn: Gtk.Button) -> None:
        removed = self.tile_store.clear_unpinned_cache()
        self._refresh_stats()
        self._update_estimate()
        self.dl_status_label.set_text(f"Pruned {removed} unpinned cached tiles.")
        self.dl_status_label.set_visible(True)

    def _refresh_stats(self) -> None:
        stats = self.tile_store.get_cache_stats()
        self.storage_row.set_subtitle(
            f"{stats['tile_count']} tiles • {_fmt_bytes(stats['total_bytes'])} • "
            f"{stats['region_count']} regions"
        )

    def _selected_zooms(self) -> tuple[int, int]:
        idx = self.detail_row.get_selected()
        if idx < 0 or idx >= len(ZOOM_PRESETS):
            idx = 2
        _, min_z, max_z = ZOOM_PRESETS[idx]
        return min_z, max_z

    def _update_estimate(self) -> None:
        min_lat, max_lat, min_lon, max_lon = self.visible_bbox
        min_z, max_z = self._selected_zooms()
        total, est_mb = estimate_download(min_lat, max_lat, min_lon, max_lon, min_z, max_z)

        if self.offline_switch.get_active():
            self.estimate_row.set_subtitle(
                f"{total} tiles (~{est_mb:.1f} MB) • Disable Offline Mode to download"
            )
            self.download_btn.set_sensitive(False)
            return

        if total > MAX_REGION_TILES:
            self.estimate_row.set_subtitle(
                f"{total} tiles (~{est_mb:.1f} MB) — Too large (max {MAX_REGION_TILES}). "
                "Zoom in closer or lower detail."
            )
            self.download_btn.set_sensitive(False)
            return

        coords = enumerate_bbox_tiles(min_lat, max_lat, min_lon, max_lon, min_z, max_z)
        cached = self.tile_store.count_cached_in_tiles(coords)
        missing = max(0, total - cached)
        self.estimate_row.set_subtitle(
            f"{total} tiles total ({cached} cached, {missing} to fetch • ~{est_mb:.1f} MB)"
        )
        self.download_btn.set_sensitive(not self._downloading)

    def _refresh_regions_list(self) -> None:
        for row in self._region_rows:
            self.regions_group.remove(row)
        self._region_rows.clear()

        regions = self.tile_store.list_regions()
        if not regions:
            empty = Adw.ActionRow(
                title="No downloaded regions yet",
                subtitle="Pan to an area on the map and tap Download Area above.",
            )
            self.regions_group.add(empty)
            self._region_rows.append(empty)
            return

        for reg in regions:
            row = Adw.ActionRow(
                title=reg["name"],
                subtitle=(
                    f"Zoom {reg['min_zoom']}–{reg['max_zoom']} • "
                    f"{reg['tile_count']} tiles • {_fmt_bytes(int(reg['bytes_size']))}"
                ),
            )
            view_btn = Gtk.Button(icon_name="find-location-symbolic")
            view_btn.add_css_class("flat")
            view_btn.set_valign(Gtk.Align.CENTER)
            view_btn.set_tooltip_text("Show region on map")
            view_btn.connect("clicked", lambda _b, r=reg: self._jump_region(r))

            del_btn = Gtk.Button(icon_name="user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("destructive-action")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text("Delete region tiles")
            del_btn.connect("clicked", lambda _b, rid=int(reg["id"]): self._delete_region(rid))

            row.add_suffix(view_btn)
            row.add_suffix(del_btn)
            self.regions_group.add(row)
            self._region_rows.append(row)

    def _jump_region(self, reg: dict) -> None:
        self.on_jump_to_region(reg)
        self.close()

    def _delete_region(self, region_id: int) -> None:
        self.tile_store.delete_region(region_id)
        self._refresh_stats()
        self._update_estimate()
        self._refresh_regions_list()
        self.on_regions_updated()

    def _on_download_clicked(self, _btn: Gtk.Button) -> None:
        if self._downloading:
            return
        min_lat, max_lat, min_lon, max_lon = self.visible_bbox
        min_z, max_z = self._selected_zooms()
        name = self.name_row.get_text().strip() or "Offline Region"

        self._downloading = True
        self.download_btn.set_sensitive(False)
        self.detail_row.set_sensitive(False)
        self.name_row.set_sensitive(False)
        self.offline_switch.set_sensitive(False)
        self.cancel_btn.set_visible(True)
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.set_text("Starting download...")
        self.progress_bar.set_visible(True)
        self.dl_status_label.set_visible(False)

        self.downloader.start(
            name=name,
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=min_lon,
            max_lon=max_lon,
            min_zoom=min_z,
            max_zoom=max_z,
            on_progress=self._on_dl_progress,
            on_complete=self._on_dl_complete,
        )

    def _on_cancel_clicked(self, _btn: Gtk.Button) -> None:
        self.cancel_btn.set_sensitive(False)
        self.downloader.cancel()

    def _on_dl_progress(
        self,
        done: int,
        total: int,
        fetched_bytes: int,
        skipped: int,
        failed: int,
    ) -> None:
        import time

        now = time.monotonic()
        if done < total and (now - self._last_progress_emit) < 0.08:
            return
        self._last_progress_emit = now

        def _update() -> bool:
            frac = min(1.0, done / max(1, total))
            self.progress_bar.set_fraction(frac)
            self.progress_bar.set_text(
                f"{done} / {total} tiles • {_fmt_bytes(fetched_bytes)}"
            )
            return False

        GLib.idle_add(_update)

    def _on_dl_complete(
        self,
        success: bool,
        cancelled: bool,
        _region_id: Optional[int],
        stats: dict,
    ) -> None:
        def _finish() -> bool:
            self._downloading = False
            self.detail_row.set_sensitive(True)
            self.name_row.set_sensitive(True)
            self.offline_switch.set_sensitive(True)
            self.cancel_btn.set_visible(False)
            self.cancel_btn.set_sensitive(True)

            if cancelled:
                self.progress_bar.set_text("Cancelled")
                self.dl_status_label.set_text(
                    f"Download cancelled ({stats['downloaded']} new tiles kept in cache)."
                )
            elif success:
                self.progress_bar.set_fraction(1.0)
                self.progress_bar.set_text("Complete")
                self.dl_status_label.set_text(
                    f"Saved {stats['present_count']} tiles ({_fmt_bytes(stats['bytes_size'])})"
                    + (f", {stats['failed']} failed" if stats["failed"] else ".")
                )
            else:
                self.dl_status_label.set_text(
                    "Download failed — check network connection and try again."
                )
            self.dl_status_label.set_visible(True)
            self._refresh_stats()
            self._update_estimate()
            self._refresh_regions_list()
            self.on_regions_updated()
            return False

        GLib.idle_add(_finish)

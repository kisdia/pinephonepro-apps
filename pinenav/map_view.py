"""Libshumate map widget wrapper with offline-first OSM tiles, GPS marker, route polyline, and region outlines."""

from __future__ import annotations

import math
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Shumate", "1.0")
from gi.repository import Gdk, Gtk, Shumate

from .gps import GPSFix
from .routing import Route
from .tiles import OfflineFirstTileSource, clamp_lat, create_renderer


def _rgba(hex_or_css: str) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(hex_or_css)
    return rgba


class _GPSPuckWidget(Gtk.DrawingArea):
    """Custom Cairo widget rendering the live blue GPS dot, accuracy ring, and heading cone."""

    def __init__(self) -> None:
        super().__init__()
        self.set_size_request(54, 54)
        self.set_can_target(False)
        self.heading: Optional[float] = None
        self.accuracy_px: float = 18.0
        self.stale: bool = False
        self.set_draw_func(self._draw)

    def update(self, heading: Optional[float], accuracy_px: float, stale: bool = False) -> None:
        self.heading = heading
        self.accuracy_px = max(10.0, min(25.0, accuracy_px))
        self.stale = stale
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        cx = width / 2.0
        cy = height / 2.0

        # Translucent accuracy halo
        if self.stale:
            cr.set_source_rgba(0.55, 0.58, 0.63, 0.20)
        else:
            cr.set_source_rgba(0.10, 0.45, 0.91, 0.22)
        cr.arc(cx, cy, self.accuracy_px, 0, 2 * math.pi)
        cr.fill()

        # Directional heading cone / arrow when moving
        if self.heading is not None:
            rad = math.radians(self.heading - 90.0)
            tip_x = cx + math.cos(rad) * 16.0
            tip_y = cy + math.sin(rad) * 16.0
            left_x = cx + math.cos(rad + 2.45) * 9.5
            left_y = cy + math.sin(rad + 2.45) * 9.5
            right_x = cx + math.cos(rad - 2.45) * 9.5
            right_y = cy + math.sin(rad - 2.45) * 9.5
            cr.move_to(tip_x, tip_y)
            cr.line_to(left_x, left_y)
            cr.line_to(right_x, right_y)
            cr.close_path()
            cr.set_source_rgba(0.10, 0.45, 0.91, 0.92)
            cr.fill()

        # Outer white border
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
        cr.arc(cx, cy, 8.5, 0, 2 * math.pi)
        cr.fill()

        # Inner GPS dot
        if self.stale:
            cr.set_source_rgba(0.45, 0.48, 0.54, 1.0)
        else:
            cr.set_source_rgba(0.10, 0.45, 0.91, 1.0)
        cr.arc(cx, cy, 6.2, 0, 2 * math.pi)
        cr.fill()


class _DestinationPinWidget(Gtk.DrawingArea):
    """Crisp drop-pin marker for selected destination."""

    def __init__(self) -> None:
        super().__init__()
        self.set_size_request(36, 44)
        self.set_valign(Gtk.Align.END)
        self.set_can_target(False)
        self.set_draw_func(self._draw)

    def _draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        cx = width / 2.0
        # Soft ground shadow
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.25)
        cr.arc(cx, height - 3.5, 5.0, 0, 2 * math.pi)
        cr.fill()

        # Teardrop pin body
        r = 11.5
        cy = 15.0
        cr.move_to(cx, height - 4.0)
        cr.curve_to(cx - 2.5, height - 13.0, cx - r, cy + 6.5, cx - r, cy)
        cr.arc(cx, cy, r, math.pi, 0.0)
        cr.curve_to(cx + r, cy + 6.5, cx + 2.5, height - 13.0, cx, height - 4.0)
        cr.close_path()
        cr.set_source_rgba(0.86, 0.19, 0.16, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.95)
        cr.set_line_width(2.0)
        cr.stroke()

        # White inner dot
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.96)
        cr.arc(cx, cy, 4.2, 0, 2 * math.pi)
        cr.fill()


class MapView(Gtk.Box):
    """Wrapper around Shumate.SimpleMap managing OSM tiles, routes, GPS puck, and gestures."""

    def __init__(
        self,
        tile_source: OfflineFirstTileSource,
        on_map_pick: Optional[Callable[[float, float], None]] = None,
        on_user_pan: Optional[Callable[[], None]] = None,
        on_viewport_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.tile_source = tile_source
        self.on_map_pick = on_map_pick
        self.on_user_pan = on_user_pan
        self.on_viewport_changed = on_viewport_changed
        self._programmatic_move = False

        self.simple_map = Shumate.SimpleMap.new()
        self.simple_map.set_hexpand(True)
        self.simple_map.set_vexpand(True)
        self.simple_map.set_show_zoom_buttons(False)

        self.renderer = create_renderer(self.tile_source)
        self.simple_map.set_map_source(self.renderer)

        self.map_widget = self.simple_map.get_map()
        self.viewport = self.simple_map.get_viewport()
        self.viewport.set_min_zoom_level(2)
        self.viewport.set_max_zoom_level(18)

        # Position scale cleanly at bottom-left, license at bottom-right/left
        scale = self.simple_map.get_scale()
        if scale is not None:
            scale.set_margin_start(10)
            scale.set_margin_bottom(8)

        # Layers: region boxes -> route line -> GPS/destination markers
        self._region_layers: list[Shumate.PathLayer] = []
        self._regions_visible: bool = True
        self._regions_data: list[dict] = []

        self.route_layer = Shumate.PathLayer.new(self.viewport)
        self.route_layer.set_stroke_width(6.0)
        self.route_layer.set_stroke_color(_rgba("#1a73e8"))
        self.simple_map.add_overlay_layer(self.route_layer)

        self.marker_layer = Shumate.MarkerLayer.new(self.viewport)
        self.simple_map.add_overlay_layer(self.marker_layer)

        self._gps_puck = _GPSPuckWidget()
        self.gps_marker = Shumate.Marker.new()
        self.gps_marker.set_child(self._gps_puck)
        self.gps_marker.set_visible(False)
        self.marker_layer.add_marker(self.gps_marker)

        self._dest_pin = _DestinationPinWidget()
        self.dest_marker = Shumate.Marker.new()
        self.dest_marker.set_child(self._dest_pin)
        self.dest_marker.set_visible(False)
        self.marker_layer.add_marker(self.dest_marker)

        # Detect user drag without stealing gesture from Shumate
        drag_watch = Gtk.GestureDrag.new()
        drag_watch.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag_watch.connect("drag-update", self._on_drag_update)
        self.map_widget.add_controller(drag_watch)

        # Long press & right click to drop destination pin anywhere
        long_press = Gtk.GestureLongPress.new()
        long_press.set_touch_only(False)
        long_press.connect("pressed", self._on_long_press)
        self.map_widget.add_controller(long_press)

        right_click = Gtk.GestureClick.new()
        right_click.set_button(3)
        right_click.connect("pressed", self._on_right_click)
        self.map_widget.add_controller(right_click)

        self.viewport.connect("notify::latitude", self._notify_vp)
        self.viewport.connect("notify::longitude", self._notify_vp)
        self.viewport.connect("notify::zoom-level", self._notify_vp)

        self.append(self.simple_map)

    def _notify_vp(self, *_args) -> None:
        if self.on_viewport_changed:
            self.on_viewport_changed()

    def _on_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if not self._programmatic_move and (abs(offset_x) > 8.0 or abs(offset_y) > 8.0):
            if self.on_user_pan:
                self.on_user_pan()

    def _on_long_press(self, _gesture, x: float, y: float) -> None:
        self._pick_at(x, y)

    def _on_right_click(self, _gesture, _n_press: int, x: float, y: float) -> None:
        self._pick_at(x, y)

    def _pick_at(self, x: float, y: float) -> None:
        if self.on_map_pick is None:
            return
        lat, lon = self.viewport.widget_coords_to_location(self.map_widget, x, y)
        if math.isfinite(lat) and math.isfinite(lon):
            self.on_map_pick(clamp_lat(lat), lon)

    def set_offline_mode(self, offline: bool) -> None:
        """Toggle strict offline mode on the tile source and reload visible map tiles."""
        self.tile_source.offline_mode = offline
        self.refresh_tiles()

    def refresh_tiles(self) -> None:
        """Force Shumate to re-request visible tiles from OfflineFirstTileSource."""
        lat = self.viewport.get_latitude()
        lon = self.viewport.get_longitude()
        zoom = self.viewport.get_zoom_level()
        self.renderer = create_renderer(self.tile_source)
        self.simple_map.set_map_source(self.renderer)
        self.viewport.set_location(lat, lon)
        self.viewport.set_zoom_level(zoom)

    def set_center(self, lat: float, lon: float, zoom: Optional[float] = None, animate: bool = False) -> None:
        """Center map viewport on coordinates."""
        self._programmatic_move = True
        try:
            target_zoom = zoom if zoom is not None else self.viewport.get_zoom_level()
            if animate and self.simple_map.get_mapped():
                self.map_widget.go_to_full(clamp_lat(lat), lon, target_zoom)
            else:
                self.viewport.set_location(clamp_lat(lat), lon)
                self.viewport.set_zoom_level(target_zoom)
        finally:
            self._programmatic_move = False

    def zoom_in(self) -> None:
        self.map_widget.zoom_in()

    def zoom_out(self) -> None:
        self.map_widget.zoom_out()

    def get_center(self) -> tuple[float, float, float]:
        return (
            float(self.viewport.get_latitude()),
            float(self.viewport.get_longitude()),
            float(self.viewport.get_zoom_level()),
        )

    def get_visible_bbox(self) -> tuple[float, float, float, float]:
        """Return (min_lat, max_lat, min_lon, max_lon) currently visible on screen."""
        w = max(self.simple_map.get_width(), 320)
        h = max(self.simple_map.get_height(), 320)
        top_lat, left_lon = self.viewport.widget_coords_to_location(self.map_widget, 0.0, 0.0)
        bot_lat, right_lon = self.viewport.widget_coords_to_location(self.map_widget, float(w), float(h))
        min_lat = clamp_lat(min(top_lat, bot_lat))
        max_lat = clamp_lat(max(top_lat, bot_lat))
        min_lon = max(-180.0, min(180.0, min(left_lon, right_lon)))
        max_lon = max(-180.0, min(180.0, max(left_lon, right_lon)))
        if abs(max_lat - min_lat) < 0.0005 or abs(max_lon - min_lon) < 0.0005:
            clat, clon, zoom = self.get_center()
            span = 180.0 / (2.0 ** max(1.0, zoom - 1.0))
            return clamp_lat(clat - span), clamp_lat(clat + span), max(-180.0, clon - span), min(180.0, clon + span)
        return min_lat, max_lat, min_lon, max_lon

    def fit_bbox(self, min_lat: float, max_lat: float, min_lon: float, max_lon: float) -> None:
        """Fit a bounding box comfortably into the current map view."""
        c_lat = (min_lat + max_lat) / 2.0
        c_lon = (min_lon + max_lon) / 2.0
        lat_span = max(0.002, abs(max_lat - min_lat) * 1.35)
        lon_span = max(0.002, abs(max_lon - min_lon) * 1.35)

        w = max(self.simple_map.get_width(), 320)
        h = max(self.simple_map.get_height(), 320)
        zoom_lon = math.log2(max(1e-6, (w / 256.0) * (360.0 / lon_span)))
        zoom_lat = math.log2(max(1e-6, (h / 256.0) * (170.0 / lat_span)))
        zoom = max(3.0, min(16.0, min(zoom_lon, zoom_lat)))
        self.set_center(c_lat, c_lon, zoom=zoom, animate=True)

    def update_gps(self, fix: Optional[GPSFix], stale: bool = False) -> None:
        """Update the blue GPS dot marker position, accuracy ring, and heading cone."""
        if fix is None:
            self.gps_marker.set_visible(False)
            return
        self.gps_marker.set_location(fix.latitude, fix.longitude)
        self.gps_marker.set_visible(True)
        # Convert accuracy meters into rough pixels at current zoom
        zoom = self.viewport.get_zoom_level()
        meters_per_px = (156543.03392 * max(0.1, math.cos(math.radians(fix.latitude)))) / (2.0 ** zoom)
        acc_px = (fix.accuracy / meters_per_px) if (fix.accuracy and meters_per_px > 0) else 16.0
        self._gps_puck.update(fix.heading, acc_px, stale=stale)

    def set_destination(self, lat: Optional[float], lon: Optional[float]) -> None:
        """Show or hide the destination pin marker."""
        if lat is None or lon is None:
            self.dest_marker.set_visible(False)
            return
        self.dest_marker.set_location(lat, lon)
        self.dest_marker.set_visible(True)

    def set_route(self, route: Optional[Route]) -> None:
        """Render or clear the route polyline on the map."""
        self.route_layer.remove_all()
        if route is None or not route.coordinates:
            return
        if route.is_offline_direct:
            self.route_layer.set_stroke_color(_rgba("#e67e22"))
            self.route_layer.set_dash([10.0, 8.0])
            self.route_layer.set_stroke_width(4.5)
        else:
            self.route_layer.set_stroke_color(_rgba("#1a73e8"))
            self.route_layer.set_dash([])
            self.route_layer.set_stroke_width(6.0)

        for lat, lon in route.coordinates:
            self.route_layer.add_node(Shumate.Coordinate.new_full(lat, lon))

    def set_offline_regions(self, regions: list[dict], visible: Optional[bool] = None) -> None:
        """Draw or hide green outlines for downloaded offline map regions."""
        self._regions_data = list(regions)
        if visible is not None:
            self._regions_visible = visible

        map_widget = self.simple_map.get_map()
        for layer in self._region_layers:
            try:
                map_widget.remove_layer(layer)
            except Exception:
                self.simple_map.remove_overlay_layer(layer)
        self._region_layers.clear()

        if not self._regions_visible:
            return

        color = _rgba("#2e7d32")
        for reg in regions:
            layer = Shumate.PathLayer.new(self.viewport)
            layer.set_stroke_color(color)
            layer.set_stroke_width(2.5)
            layer.set_dash([8.0, 6.0])
            min_lat = float(reg["min_lat"])
            max_lat = float(reg["max_lat"])
            min_lon = float(reg["min_lon"])
            max_lon = float(reg["max_lon"])
            for lat, lon in [
                (min_lat, min_lon),
                (min_lat, max_lon),
                (max_lat, max_lon),
                (max_lat, min_lon),
                (min_lat, min_lon),
            ]:
                layer.add_node(Shumate.Coordinate.new_full(lat, lon))
            # Keep region outline beneath route & markers using exported libshumate symbol
            if getattr(self, "route_layer", None) is not None:
                map_widget.insert_layer_behind(layer, self.route_layer)
            else:
                self.simple_map.add_overlay_layer(layer)
            self._region_layers.append(layer)

"""GTK4 + Libadwaita mobile UI for PineWeather (Globe.gl + 72h slider + 3-day forecast + space weather)."""

from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID, APP_NAME
from .globe_view import WeatherGlobeWidget
from .models import (
    GLOBE_CITY_NAMES,
    WORLD_CITIES,
    DailyForecast,
    HourlyPoint,
    SavedLocation,
    StormAlert,
    WeatherBundle,
    WeatherState,
    build_fallback_bundle,
    deg_to_compass,
    format_temp,
    format_wind,
    load_cached_bundle,
    load_state,
    save_state,
    subsolar_point,
    wmo_info,
)
from .weather_api import fetch_all_weather, search_locations

LAYERS: tuple[tuple[str, str], ...] = (
    ("temp", "Temp"),
    ("clouds", "Clouds"),
    ("rain", "Rain"),
    ("wind", "Wind"),
    ("space", "Space"),
)


def _load_css() -> None:
    css_path = Path(__file__).resolve().parent / "style.css"
    if not css_path.is_file():
        return
    prov = Gtk.CssProvider()
    prov.load_from_path(str(css_path))
    disp = Gdk.Display.get_default()
    if disp is not None:
        Gtk.StyleContext.add_provider_for_display(disp, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class PineWeatherWindow(Adw.ApplicationWindow):
    """Main responsive mobile window for PineWeather."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        state_path: Optional[Path] = None,
        offline_only: bool = False,
        initial_bundle: Optional[WeatherBundle] = None,
    ) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.add_css_class("weather-win")
        self.set_default_size(360, 680)
        self.set_size_request(320, 480)

        self._state_path = state_path
        self._offline_only = offline_only
        self.state: WeatherState = load_state(state_path)
        self._cleaned_up = False
        self._play_timer_id: int = 0
        self._playing = False
        self._hour_idx = 0
        self._suppress_slider = False
        self._fetch_seq = 0
        self._mini_hour_btns: List[tuple[int, Gtk.Button]] = []
        self._layer_btns: Dict[str, Gtk.Button] = {}

        cur_loc = self.current_location
        if initial_bundle is not None:
            self.bundle: WeatherBundle = initial_bundle
        else:
            cached = load_cached_bundle()
            if cached and abs(cached.location.lat - cur_loc.lat) < 0.25 and abs(cached.location.lng - cur_loc.lng) < 0.25:
                self.bundle = cached
            else:
                self.bundle = build_fallback_bundle(cur_loc)

        self._build_ui()
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("close-request", self._on_close_request)

        self._apply_bundle_to_ui(focus_globe=True)
        if not self._offline_only:
            GLib.idle_add(self._trigger_refresh)

    @property
    def current_location(self) -> SavedLocation:
        if not self.state.locations:
            return SavedLocation("London", "United Kingdom", 51.5074, -0.1278, "Europe/London")
        idx = max(0, min(len(self.state.locations) - 1, self.state.selected_index))
        return self.state.locations[idx]

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        # Header Bar
        hb = Adw.HeaderBar()
        hb.set_show_end_title_buttons(True)
        toolbar_view.add_top_bar(hb)

        self.loc_btn = Gtk.Button()
        self.loc_btn.add_css_class("loc-btn")
        self.loc_btn.set_tooltip_text("Search or switch city")
        loc_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.loc_lbl = Gtk.Label(label=f"📍 {self.current_location.name}")
        self.loc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.loc_lbl.set_max_width_chars(16)
        caret = Gtk.Label(label="▾")
        loc_box.append(self.loc_lbl)
        loc_box.append(caret)
        self.loc_btn.set_child(loc_box)
        self.loc_btn.connect("clicked", lambda *_: self.open_location_dialog())
        hb.set_title_widget(self.loc_btn)

        self.unit_btn = Gtk.Button(label=f"°{self.state.temp_unit}")
        self.unit_btn.add_css_class("hdr-pill")
        self.unit_btn.set_tooltip_text("Toggle Celsius / Fahrenheit")
        self.unit_btn.connect("clicked", lambda *_: self.toggle_temp_unit())
        hb.pack_start(self.unit_btn)

        self.reset_btn = Gtk.Button()
        self.reset_btn.set_icon_name("find-location-symbolic")
        self.reset_btn.add_css_class("hdr-pill")
        self.reset_btn.set_tooltip_text("Focus selected location on globe")
        self.reset_btn.connect("clicked", lambda *_: self.focus_current_location())
        hb.pack_end(self.reset_btn)

        self.refresh_btn = Gtk.Button()
        self.refresh_btn.set_icon_name("view-refresh-symbolic")
        self.refresh_btn.add_css_class("hdr-pill")
        self.refresh_btn.set_tooltip_text("Refresh live weather & NOAA SWPC")
        self.refresh_btn.connect("clicked", lambda *_: self._trigger_refresh())
        hb.pack_end(self.refresh_btn)

        # Scrollable main vertical stack
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        toolbar_view.set_content(scroller)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        main_box.set_margin_start(8)
        main_box.set_margin_end(8)
        main_box.set_margin_top(6)
        main_box.set_margin_bottom(14)
        scroller.set_child(main_box)

        # 1. Layer Switcher Bar
        layer_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        layer_bar.set_homogeneous(True)
        for key, title in LAYERS:
            btn = Gtk.Button(label=title)
            btn.add_css_class("layer-btn")
            if key == self.state.active_layer:
                btn.add_css_class("layer-active")
            btn.connect("clicked", lambda _b, k=key: self.set_layer(k))
            self._layer_btns[key] = btn
            layer_bar.append(btn)
        main_box.append(layer_bar)

        # 2. 3D Globe.gl Weather Map
        self.globe = WeatherGlobeWidget(on_location_picked=self._on_globe_picked)
        main_box.append(self.globe)

        # 3. Hourly Forecast Slider Card + 2x2 Metrics + Mini-Strip
        slider_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        slider_card.add_css_class("card-box")
        main_box.append(slider_card)

        slider_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.play_btn = Gtk.Button(label="▶")
        self.play_btn.add_css_class("hdr-pill")
        self.play_btn.set_tooltip_text("Play / pause 72h timelapse")
        self.play_btn.connect("clicked", lambda *_: self.toggle_timelapse())
        slider_hdr.append(self.play_btn)

        self.slider_time_lbl = Gtk.Label(label="Now")
        self.slider_time_lbl.add_css_class("slider-time")
        self.slider_time_lbl.set_hexpand(True)
        self.slider_time_lbl.set_xalign(0.0)
        self.slider_time_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        slider_hdr.append(self.slider_time_lbl)

        self.status_badge = Gtk.Label(label="Offline")
        self.status_badge.add_css_class("muted-lbl")
        slider_hdr.append(self.status_badge)

        self.now_btn = Gtk.Button(label="Now")
        self.now_btn.add_css_class("hdr-pill")
        self.now_btn.connect("clicked", lambda *_: self.set_hour_index(0))
        slider_hdr.append(self.now_btn)
        slider_card.append(slider_hdr)

        self.hour_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 71, 1)
        self.hour_scale.set_draw_value(False)
        self.hour_scale.set_hexpand(True)
        self.hour_scale.connect("value-changed", self._on_slider_changed)
        slider_card.append(self.hour_scale)

        # 2x2 Live Metrics Grid for scrubbed hour
        m_grid = Gtk.Grid(column_spacing=6, row_spacing=6)
        m_grid.set_column_homogeneous(True)
        slider_card.append(m_grid)

        self.m_temp_val, self.m_temp_sub, tile_temp = self._make_metric_tile("TEMPERATURE")
        self.m_cloud_val, self.m_cloud_sub, tile_cloud = self._make_metric_tile("CLOUD COVER")
        self.m_rain_val, self.m_rain_sub, tile_rain = self._make_metric_tile("RAIN AMOUNT")
        self.m_wind_val, self.m_wind_sub, tile_wind = self._make_metric_tile("WIND & GUSTS")

        m_grid.attach(tile_temp, 0, 0, 1, 1)
        m_grid.attach(tile_cloud, 1, 0, 1, 1)
        m_grid.attach(tile_rain, 0, 1, 1, 1)
        m_grid.attach(tile_wind, 1, 1, 1, 1)

        # Horizontal Mini-Hourly Strip
        strip_scroll = Gtk.ScrolledWindow()
        strip_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        strip_scroll.set_min_content_height(56)
        self.mini_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        strip_scroll.set_child(self.mini_strip)
        slider_card.append(strip_scroll)

        # 4. Next 3-Day Forecast Card
        daily_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        daily_card.add_css_class("card-box")
        main_box.append(daily_card)

        daily_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        d_title = Gtk.Label(label="NEXT 3-DAY FORECAST")
        d_title.add_css_class("section-title")
        d_title.set_hexpand(True)
        d_title.set_xalign(0.0)
        daily_hdr.append(d_title)
        self.fetched_lbl = Gtk.Label(label="")
        self.fetched_lbl.add_css_class("muted-lbl")
        daily_hdr.append(self.fetched_lbl)
        daily_card.append(daily_hdr)

        self.daily_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        daily_card.append(self.daily_list_box)

        # 5. Storm Alerts Card
        alerts_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        alerts_card.add_css_class("card-box")
        main_box.append(alerts_card)

        al_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        al_title = Gtk.Label(label="STORM ALERTS")
        al_title.add_css_class("section-title")
        al_title.set_hexpand(True)
        al_title.set_xalign(0.0)
        al_hdr.append(al_title)
        self.alert_badge = Gtk.Label(label="Calm")
        self.alert_badge.add_css_class("badge-ok")
        al_hdr.append(self.alert_badge)
        alerts_card.append(al_hdr)

        self.alerts_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        alerts_card.append(self.alerts_list_box)

        # 6. Space Weather Card (NOAA SWPC)
        space_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        space_card.add_css_class("card-box")
        main_box.append(space_card)

        sp_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sp_title = Gtk.Label(label="SPACE WEATHER · NOAA SWPC")
        sp_title.add_css_class("section-title")
        sp_title.set_hexpand(True)
        sp_title.set_xalign(0.0)
        sp_title.set_ellipsize(Pango.EllipsizeMode.END)
        sp_hdr.append(sp_title)

        aurora_btn = Gtk.Button(label="Aurora")
        aurora_btn.add_css_class("hdr-pill")
        aurora_btn.connect("clicked", lambda *_: self.show_aurora_on_globe())
        sp_hdr.append(aurora_btn)
        space_card.append(sp_hdr)

        # R / S / G scale pills
        rsg_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        rsg_row.set_homogeneous(True)
        self.r_pill = Gtk.Label(label="R0 Radio")
        self.r_pill.add_css_class("space-pill")
        self.s_pill = Gtk.Label(label="S0 Solar")
        self.s_pill.add_css_class("space-pill")
        self.g_pill = Gtk.Label(label="G0 Geomag")
        self.g_pill.add_css_class("space-pill")
        rsg_row.append(self.r_pill)
        rsg_row.append(self.s_pill)
        rsg_row.append(self.g_pill)
        space_card.append(rsg_row)

        # Space metrics 2x2 grid
        sp_grid = Gtk.Grid(column_spacing=6, row_spacing=6)
        sp_grid.set_column_homogeneous(True)
        space_card.append(sp_grid)

        self.sp_kp_val, self.sp_kp_sub, sp_t1 = self._make_metric_tile("KP INDEX")
        self.sp_aur_val, self.sp_aur_sub, sp_t2 = self._make_metric_tile("AURORA OVAL")
        self.sp_wind_val, self.sp_wind_sub, sp_t3 = self._make_metric_tile("SOLAR WIND")
        self.sp_flare_val, self.sp_flare_sub, sp_t4 = self._make_metric_tile("X-RAY & IMF")
        sp_grid.attach(sp_t1, 0, 0, 1, 1)
        sp_grid.attach(sp_t2, 1, 0, 1, 1)
        sp_grid.attach(sp_t3, 0, 1, 1, 1)
        sp_grid.attach(sp_t4, 1, 1, 1, 1)

        self.space_outlook_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        space_card.append(self.space_outlook_box)

    def _make_metric_tile(self, kicker: str) -> tuple[Gtk.Label, Gtk.Label, Gtk.Box]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("metric-tile")
        k_lbl = Gtk.Label(label=kicker)
        k_lbl.add_css_class("metric-kicker")
        k_lbl.set_xalign(0.0)
        val_lbl = Gtk.Label(label="—")
        val_lbl.add_css_class("metric-val")
        val_lbl.set_xalign(0.0)
        val_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        sub_lbl = Gtk.Label(label="—")
        sub_lbl.add_css_class("metric-sub")
        sub_lbl.set_xalign(0.0)
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(k_lbl)
        box.append(val_lbl)
        box.append(sub_lbl)
        return val_lbl, sub_lbl, box

    # ------------------------------------------------------------------
    # Data Refresh & Globe Updates
    # ------------------------------------------------------------------
    def _trigger_refresh(self) -> bool:
        if self._offline_only or self._cleaned_up:
            return False
        self._fetch_seq += 1
        seq = self._fetch_seq
        loc = self.current_location
        self.status_badge.set_label("Syncing…")
        self.refresh_btn.set_sensitive(False)

        def worker() -> None:
            bundle = fetch_all_weather(loc)
            GLib.idle_add(self._on_fetch_done, seq, bundle)

        threading.Thread(target=worker, daemon=True).start()
        return False

    def _on_fetch_done(self, seq: int, bundle: WeatherBundle) -> bool:
        self.refresh_btn.set_sensitive(True)
        if self._cleaned_up or seq != self._fetch_seq:
            return False
        self.bundle = bundle
        self._apply_bundle_to_ui(focus_globe=False)
        return False

    def _apply_bundle_to_ui(self, *, focus_globe: bool) -> None:
        self.loc_lbl.set_label(f"📍 {self.bundle.location.name}")
        self.unit_btn.set_label(f"°{self.state.temp_unit}")
        self.status_badge.set_label("Offline Preview" if self.bundle.is_offline_fallback else "Live")
        self.fetched_lbl.set_label(self.bundle.fetched_utc)

        max_h = max(0, len(self.bundle.hourly) - 1)
        self._hour_idx = max(0, min(max_h, self._hour_idx))
        self._suppress_slider = True
        self.hour_scale.set_range(0, max(1, max_h))
        self.hour_scale.set_value(self._hour_idx)
        self._suppress_slider = False

        if self.bundle.grid is not None:
            g = self.bundle.grid
            self.globe.set_grid({
                "lats": g.lats,
                "lngs": g.lngs,
                "temp": g.temp,
                "cloud": g.cloud,
                "rain": g.rain,
                "wind_spd": g.wind_spd,
                "wind_dir": g.wind_dir,
            })

        self._rebuild_mini_strip()
        self._rebuild_daily_list()
        self._rebuild_alerts_list()
        self._update_space_weather_card()
        self._update_active_hour_views()

        if focus_globe:
            self.globe.focus_point(self.bundle.location.lat, self.bundle.location.lng, 2.0)

    def _rebuild_mini_strip(self) -> None:
        while child := self.mini_strip.get_first_child():
            self.mini_strip.remove(child)
        self._mini_hour_btns.clear()

        offset = self.bundle.utc_offset_sec
        for idx, pt in enumerate(self.bundle.hourly[:24]):
            dt_local = datetime.fromtimestamp(pt.epoch_sec + offset, tz=timezone.utc)
            ico, _, _ = wmo_info(pt.wmo_code, pt.is_day)
            btn = Gtk.Button()
            btn.add_css_class("mini-hour-btn")
            if idx == self._hour_idx:
                btn.add_css_class("mini-active")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            t_lbl = Gtk.Label(label="Now" if idx == 0 else dt_local.strftime("%H:%M"))
            t_lbl.add_css_class("muted-lbl")
            i_lbl = Gtk.Label(label=f"{ico} {format_temp(pt.temp_c, self.state.temp_unit, with_unit=False)}")
            i_lbl.set_markup(f"<b>{ico} {format_temp(pt.temp_c, self.state.temp_unit, with_unit=False)}</b>")
            box.append(t_lbl)
            box.append(i_lbl)
            btn.set_child(box)
            btn.connect("clicked", lambda _b, h=idx: self.set_hour_index(h))
            self._mini_hour_btns.append((idx, btn))
            self.mini_strip.append(btn)

    def _rebuild_daily_list(self) -> None:
        while child := self.daily_list_box.get_first_child():
            self.daily_list_box.remove(child)

        for d_idx, day in enumerate(self.bundle.daily[:4]):
            ico, cond, _ = wmo_info(day.wmo_code, True)
            try:
                dt = datetime.strptime(day.date_str, "%Y-%m-%d")
                day_name = "Today" if d_idx == 0 else dt.strftime("%a %d")
            except ValueError:
                day_name = day.date_str

            btn = Gtk.Button()
            btn.add_css_class("day-row")
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            lbl_day = Gtk.Label(label=f"{day_name}  {ico} {cond}")
            lbl_day.set_hexpand(True)
            lbl_day.set_xalign(0.0)
            lbl_day.set_ellipsize(Pango.EllipsizeMode.END)
            top.append(lbl_day)

            t_range = (
                f"{format_temp(day.temp_min_c, self.state.temp_unit, False)} / "
                f"{format_temp(day.temp_max_c, self.state.temp_unit, True)}"
            )
            lbl_t = Gtk.Label(label=t_range)
            lbl_t.set_markup(f"<b>{t_range}</b>")
            top.append(lbl_t)
            row.append(top)

            sub_txt = (
                f"☁ {round(day.cloud_pct)}%  ·  🌧 {day.precip_mm:.1f} mm ({day.precip_prob_pct}%)  ·  "
                f"💨 {format_wind(day.wind_max_kmh, self.state.wind_unit)}"
            )
            if day.gust_max_kmh > day.wind_max_kmh + 6:
                sub_txt += f" (gust {format_wind(day.gust_max_kmh, self.state.wind_unit)})"
            lbl_sub = Gtk.Label(label=sub_txt)
            lbl_sub.add_css_class("muted-lbl")
            lbl_sub.set_xalign(0.0)
            lbl_sub.set_ellipsize(Pango.EllipsizeMode.END)
            row.append(lbl_sub)

            btn.set_child(row)
            target_hour = min(max(0, len(self.bundle.hourly) - 1), d_idx * 24 + (0 if d_idx == 0 else 12))
            btn.connect("clicked", lambda _b, h=target_hour: self.set_hour_index(h))
            self.daily_list_box.append(btn)

    def _rebuild_alerts_list(self) -> None:
        while child := self.alerts_list_box.get_first_child():
            self.alerts_list_box.remove(child)

        alerts = self.bundle.alerts
        for cls in ("badge-ok", "badge-warn", "badge-danger"):
            self.alert_badge.remove_css_class(cls)

        if not alerts:
            self.alert_badge.set_label("Calm")
            self.alert_badge.add_css_class("badge-ok")
            lbl = Gtk.Label(label="No severe weather warnings or tropical storms active.")
            lbl.add_css_class("muted-lbl")
            lbl.set_wrap(True)
            lbl.set_xalign(0.0)
            self.alerts_list_box.append(lbl)
            return

        has_ext = any(a.severity == "extreme" for a in alerts)
        self.alert_badge.set_label(f"{len(alerts)} Active")
        self.alert_badge.add_css_class("badge-danger" if has_ext else "badge-warn")

        for al in alerts[:6]:
            btn = Gtk.Button()
            btn.add_css_class("alert-row")
            if al.severity == "extreme":
                btn.add_css_class("sev-extreme")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t = Gtk.Label(label=f"⚠ {al.title}")
            t.set_xalign(0.0)
            t.set_ellipsize(Pango.EllipsizeMode.END)
            t.set_markup(f"<b>⚠ {GLib.markup_escape_text(al.title)}</b>")
            s = Gtk.Label(label=f"{al.source} · {al.summary}")
            s.add_css_class("muted-lbl")
            s.set_wrap(True)
            s.set_xalign(0.0)
            box.append(t)
            box.append(s)
            btn.set_child(box)
            btn.connect("clicked", lambda _b, alert=al: self._focus_alert(alert))
            self.alerts_list_box.append(btn)

    def _focus_alert(self, alert: StormAlert) -> None:
        self.set_hour_index(alert.hour_index)
        if alert.category in ("thunderstorm", "rain", "cyclone", "flood"):
            self.set_layer("rain")
        elif alert.category == "wind":
            self.set_layer("wind")
        self.globe.focus_point(alert.lat, alert.lng, 1.6)
        self._toast(f"Focused {alert.location_name}")

    def _update_space_weather_card(self) -> None:
        sp = self.bundle.space
        self._style_scale_pill(self.r_pill, "R", sp.r_scale, sp.r_text, "Radio")
        self._style_scale_pill(self.s_pill, "S", sp.s_scale, sp.s_text, "Solar")
        self._style_scale_pill(self.g_pill, "G", sp.g_scale, sp.g_text, "Geomag")

        kp_lvl = "Storm" if sp.kp_index >= 5.0 else ("Active" if sp.kp_index >= 4.0 else ("Unsettled" if sp.kp_index >= 3.0 else "Quiet"))
        self.sp_kp_val.set_label(f"{sp.kp_index:.1f} ({kp_lvl})")
        self.sp_kp_sub.set_label(f"24h peak Kp {sp.kp_max_24h:.1f}")

        self.sp_aur_val.set_label(f">{sp.aurora_lat_deg:.0f}° lat")
        self.sp_aur_sub.set_label("N & S aurora horizon")

        self.sp_wind_val.set_label(f"{sp.solar_wind_km_s} km/s")
        self.sp_wind_sub.set_label(f"Bz {sp.bz_nt:+.1f} nT")

        self.sp_flare_val.set_label(sp.xray_class)
        self.sp_flare_sub.set_label(f"IMF Bt {sp.bt_nt:.1f} nT")

        while child := self.space_outlook_box.get_first_child():
            self.space_outlook_box.remove(child)
        for o in sp.outlook_days[:3]:
            lbl = Gtk.Label(
                label=f"{o.date_str}: R1-2 {o.r_minor_prob}% · R3+ {o.r_major_prob}% · S1+ {o.s_prob}% · G{o.g_scale}"
            )
            lbl.add_css_class("muted-lbl")
            lbl.set_xalign(0.0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            self.space_outlook_box.append(lbl)

    @staticmethod
    def _style_scale_pill(lbl: Gtk.Label, code: str, scale: int, text: str, name: str) -> None:
        for cls in ("sp-quiet", "sp-minor", "sp-storm"):
            lbl.remove_css_class(cls)
        if scale >= 3:
            lbl.add_css_class("sp-storm")
        elif scale >= 1:
            lbl.add_css_class("sp-minor")
        else:
            lbl.add_css_class("sp-quiet")
        desc = name if text == "none" else text.title()
        lbl.set_label(f"{code}{scale} · {desc}")

    def _update_active_hour_views(self) -> None:
        if not self.bundle.hourly:
            return
        idx = max(0, min(len(self.bundle.hourly) - 1, self._hour_idx))
        pt: HourlyPoint = self.bundle.hourly[idx]

        dt_utc = datetime.fromtimestamp(pt.epoch_sec, tz=timezone.utc)
        dt_local = datetime.fromtimestamp(pt.epoch_sec + self.bundle.utc_offset_sec, tz=timezone.utc)
        if idx == 0:
            self.slider_time_lbl.set_label(f"Now · {dt_local.strftime('%a %H:%M')}")
        else:
            self.slider_time_lbl.set_label(f"+{idx}h · {dt_local.strftime('%a %H:%M')}")

        ico, cond, _ = wmo_info(pt.wmo_code, pt.is_day)
        self.m_temp_val.set_label(format_temp(pt.temp_c, self.state.temp_unit, True))
        self.m_temp_sub.set_label(f"Feels {format_temp(pt.feels_c, self.state.temp_unit, True)} · {ico} {cond}")

        self.m_cloud_val.set_label(f"{round(pt.cloud_pct)}%")
        self.m_cloud_sub.set_label(f"RH {pt.humidity_pct}% · {round(pt.pressure_hpa)} hPa")

        self.m_rain_val.set_label(f"{pt.rain_mm:.1f} mm")
        self.m_rain_sub.set_label(f"Chance {pt.precip_prob_pct}% · UV {pt.uv_index:.1f}")

        comp = deg_to_compass(pt.wind_dir_deg)
        self.m_wind_val.set_label(f"{format_wind(pt.wind_kmh, self.state.wind_unit)} {comp}")
        self.m_wind_sub.set_label(f"Gusts {format_wind(pt.gust_kmh, self.state.wind_unit)}")

        for m_idx, btn in self._mini_hour_btns:
            if m_idx == idx:
                btn.add_css_class("mini-active")
            else:
                btn.remove_css_class("mini-active")

        sun_lat, sun_lng = subsolar_point(dt_utc)
        cities_payload = self._build_globe_cities_payload(idx)
        alerts_payload = [
            {"lat": a.lat, "lng": a.lng, "severity": a.severity}
            for a in self.bundle.alerts
            if abs(a.hour_index - idx) <= 8 or a.source == "GDACS"
        ]
        self.globe.set_frame({
            "layer": self.state.active_layer,
            "hourIdx": idx,
            "sunLat": sun_lat,
            "sunLng": sun_lng,
            "kp": self.bundle.space.kp_index,
            "tempUnit": self.state.temp_unit,
            "cities": cities_payload,
            "alerts": alerts_payload,
        })

    def _build_globe_cities_payload(self, hour_idx: int) -> List[Dict[str, Any]]:
        pt_sel = self.bundle.hourly[hour_idx]
        ico_sel, _, _ = wmo_info(pt_sel.wmo_code, pt_sel.is_day)
        sel_loc = self.bundle.location
        out: List[Dict[str, Any]] = [
            {
                "id": "sel-loc",
                "name": sel_loc.name,
                "tempText": format_temp(pt_sel.temp_c, self.state.temp_unit, False),
                "icon": ico_sel,
                "lat": sel_loc.lat,
                "lng": sel_loc.lng,
                "selected": True,
            }
        ]
        grid = self.bundle.grid
        by_name = {c[0]: c for c in WORLD_CITIES}
        for name in GLOBE_CITY_NAMES:
            c = by_name.get(name)
            if c is None:
                continue
            if abs(c[2] - sel_loc.lat) < 1.5 and abs(c[3] - sel_loc.lng) < 1.5:
                continue
            temp_c, ico = self._sample_grid_city(grid, hour_idx, c[2], c[3])
            out.append({
                "id": f"gc-{name.lower().replace(' ', '-')}",
                "name": name,
                "tempText": format_temp(temp_c, self.state.temp_unit, False),
                "icon": ico,
                "lat": c[2],
                "lng": c[3],
                "selected": False,
            })
        return out

    @staticmethod
    def _sample_grid_city(grid: Any, hour_idx: int, lat: float, lng: float) -> tuple[float, str]:
        if grid is None or not grid.temp:
            return 15.0, "☀"
        h = max(0, min(len(grid.temp) - 1, hour_idx))
        lats, lngs = grid.lats, grid.lngs
        n_lat, n_lng = len(lats), len(lngs)

        i0, i1, ty = 0, 0, 0.0
        if lat <= lats[0]:
            i0 = i1 = 0
        elif lat >= lats[-1]:
            i0 = i1 = n_lat - 1
        else:
            for k in range(n_lat - 1):
                if lats[k] <= lat <= lats[k + 1]:
                    i0, i1 = k, k + 1
                    ty = (lat - lats[k]) / (lats[k + 1] - lats[k])
                    break

        j0, j1, tx = n_lng - 1, 0, 0.0
        span = (lngs[0] + 360.0) - lngs[-1]
        if lng < lngs[0]:
            tx = ((lng + 360.0) - lngs[-1]) / span
        elif lng >= lngs[-1]:
            tx = (lng - lngs[-1]) / span
        else:
            for k in range(n_lng - 1):
                if lngs[k] <= lng <= lngs[k + 1]:
                    j0, j1 = k, k + 1
                    tx = (lng - lngs[k]) / (lngs[k + 1] - lngs[k])
                    break

        vals = grid.temp[h]
        v00 = vals[i0 * n_lng + j0]
        v01 = vals[i0 * n_lng + j1]
        v10 = vals[i1 * n_lng + j0]
        v11 = vals[i1 * n_lng + j1]
        temp_c = (v00 + (v01 - v00) * tx) * (1.0 - ty) + (v10 + (v11 - v10) * tx) * ty

        ni = i1 if ty >= 0.5 else i0
        nj = j1 if tx >= 0.5 else j0
        wmo = grid.wmo[h][ni * n_lng + nj] if grid.wmo else 1
        ico, _, _ = wmo_info(wmo, True)
        return round(temp_c, 1), ico

    # ------------------------------------------------------------------
    # User Interactions
    # ------------------------------------------------------------------
    def set_layer(self, layer: str) -> None:
        if layer not in ("temp", "clouds", "rain", "wind", "space"):
            return
        self.state.active_layer = layer
        for k, btn in self._layer_btns.items():
            if k == layer:
                btn.add_css_class("layer-active")
            else:
                btn.remove_css_class("layer-active")
        save_state(self.state, self._state_path)
        self._update_active_hour_views()

    def show_aurora_on_globe(self) -> None:
        self.set_layer("space")
        self.globe.focus_point(66.0, self.bundle.location.lng, 2.05)

    def focus_current_location(self) -> None:
        self.globe.focus_point(self.bundle.location.lat, self.bundle.location.lng, 2.0)

    def set_hour_index(self, idx: int) -> None:
        max_h = max(0, len(self.bundle.hourly) - 1)
        clamped = max(0, min(max_h, int(idx)))
        self._hour_idx = clamped
        self._suppress_slider = True
        self.hour_scale.set_value(clamped)
        self._suppress_slider = False
        self._update_active_hour_views()

    def _on_slider_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_slider:
            return
        self._hour_idx = int(round(scale.get_value()))
        self._update_active_hour_views()

    def toggle_timelapse(self) -> None:
        if self._playing:
            self._stop_timelapse()
        else:
            self._playing = True
            self.play_btn.set_label("⏸")
            self._play_timer_id = GLib.timeout_add(650, self._on_play_tick)

    def _stop_timelapse(self) -> None:
        self._playing = False
        self.play_btn.set_label("▶")
        if self._play_timer_id:
            GLib.source_remove(self._play_timer_id)
            self._play_timer_id = 0

    def _on_play_tick(self) -> bool:
        if not self._playing or self._cleaned_up:
            return False
        max_h = max(1, len(self.bundle.hourly) - 1)
        nxt = (self._hour_idx + 1) % (max_h + 1)
        self.set_hour_index(nxt)
        return True

    def toggle_temp_unit(self) -> None:
        if self.state.temp_unit == "C":
            self.state.temp_unit = "F"
            self.state.wind_unit = "mph"
        else:
            self.state.temp_unit = "C"
            self.state.wind_unit = "kmh"
        save_state(self.state, self._state_path)
        self._apply_bundle_to_ui(focus_globe=False)

    def _on_globe_picked(self, lat: float, lng: float, name: str) -> None:
        if name:
            for c in WORLD_CITIES:
                if c[0].lower() == name.lower():
                    self.select_or_add_location(SavedLocation(c[0], c[1], c[2], c[3], c[4]))
                    return
        label = name or f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'}, {abs(lng):.1f}°{'E' if lng >= 0 else 'W'}"
        self.select_or_add_location(SavedLocation(label, "Globe Pick", round(lat, 2), round(lng, 2), "auto"))

    def select_or_add_location(self, loc: SavedLocation) -> None:
        for i, existing in enumerate(self.state.locations):
            if abs(existing.lat - loc.lat) < 0.15 and abs(existing.lng - loc.lng) < 0.15:
                self.state.selected_index = i
                break
        else:
            self.state.locations.insert(0, loc)
            self.state.locations = self.state.locations[:12]
            self.state.selected_index = 0
        save_state(self.state, self._state_path)
        if self._offline_only:
            self.bundle = build_fallback_bundle(self.current_location)
            self._apply_bundle_to_ui(focus_globe=True)
        else:
            self.loc_lbl.set_label(f"📍 {self.current_location.name}")
            self.globe.focus_point(self.current_location.lat, self.current_location.lng, 2.0)
            self._trigger_refresh()

    # ------------------------------------------------------------------
    # Location Search & Saved Cities Dialog
    # ------------------------------------------------------------------
    def open_location_dialog(self) -> None:
        dlg = Adw.Dialog()
        dlg.set_title("Locations")
        dlg.set_content_width(340)
        dlg.set_content_height(460)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        dlg.set_child(outer)

        hdr = Adw.HeaderBar()
        outer.append(hdr)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_margin_start(10)
        body.set_margin_end(10)
        body.set_margin_top(8)
        body.set_margin_bottom(10)
        outer.append(body)

        search_entry = Gtk.SearchEntry(placeholder_text="Search city (e.g. Zurich, Osaka)…")
        body.append(search_entry)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        body.append(scroller)

        res_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scroller.set_child(res_box)

        def populate(saved_first: bool, results: List[SavedLocation]) -> None:
            while child := res_box.get_first_child():
                res_box.remove(child)
            if saved_first:
                s_hdr = Gtk.Label(label="SAVED LOCATIONS")
                s_hdr.add_css_class("section-title")
                s_hdr.set_xalign(0.0)
                res_box.append(s_hdr)
                for idx, loc in enumerate(self.state.locations):
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                    sel_btn = Gtk.Button()
                    sel_btn.add_css_class("day-row")
                    sel_btn.set_hexpand(True)
                    sel_lbl = Gtk.Label(label=f"{'★ ' if idx == self.state.selected_index else ''}{loc.label}")
                    sel_lbl.set_xalign(0.0)
                    sel_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    sel_btn.set_child(sel_lbl)
                    sel_btn.connect("clicked", lambda _b, l=loc: (dlg.close(), self.select_or_add_location(l)))
                    row.append(sel_btn)
                    if len(self.state.locations) > 1:
                        del_btn = Gtk.Button(label="✕")
                        del_btn.add_css_class("hdr-pill")
                        del_btn.connect("clicked", lambda _b, rm_idx=idx: _remove_saved(rm_idx))
                        row.append(del_btn)
                    res_box.append(row)

            c_hdr = Gtk.Label(label="SEARCH RESULTS" if not saved_first else "POPULAR WORLD CITIES")
            c_hdr.add_css_class("section-title")
            c_hdr.set_xalign(0.0)
            res_box.append(c_hdr)
            for cand in results:
                b = Gtk.Button()
                b.add_css_class("day-row")
                bl = Gtk.Label(label=f"+ {cand.label}")
                bl.set_xalign(0.0)
                bl.set_ellipsize(Pango.EllipsizeMode.END)
                b.set_child(bl)
                b.connect("clicked", lambda _b, l=cand: (dlg.close(), self.select_or_add_location(l)))
                res_box.append(b)

        def _remove_saved(rm_idx: int) -> None:
            if len(self.state.locations) <= 1:
                return
            del self.state.locations[rm_idx]
            self.state.selected_index = max(0, min(self.state.selected_index, len(self.state.locations) - 1))
            save_state(self.state, self._state_path)
            populate(True, [SavedLocation(c[0], c[1], c[2], c[3], c[4]) for c in WORLD_CITIES[:8]])

        def _on_search_changed(_entry: Gtk.SearchEntry) -> None:
            q = search_entry.get_text().strip()
            if not q:
                populate(True, [SavedLocation(c[0], c[1], c[2], c[3], c[4]) for c in WORLD_CITIES[:8]])
                return
            if self._offline_only:
                ql = q.lower()
                local_hits = [SavedLocation(c[0], c[1], c[2], c[3], c[4]) for c in WORLD_CITIES if ql in c[0].lower() or ql in c[1].lower()]
                populate(False, local_hits)
                return

            def search_worker(query_text: str) -> None:
                hits = search_locations(query_text)
                GLib.idle_add(lambda: (search_entry.get_text().strip() == query_text and populate(False, hits), False)[1])

            threading.Thread(target=search_worker, args=(q,), daemon=True).start()

        search_entry.connect("search-changed", _on_search_changed)
        populate(True, [SavedLocation(c[0], c[1], c[2], c[3], c[4]) for c in WORLD_CITIES[:8]])
        dlg.present(self)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _toast(self, msg: str) -> None:
        t = Adw.Toast(title=msg, timeout=2)
        self.toast_overlay.add_toast(t)

    def _on_active_changed(self, *_args) -> None:
        self.globe.set_paused(self._cleaned_up or (not self.props.is_active))

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._stop_timelapse()
        self.globe.set_paused(True)
        self.globe.shutdown()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineWeatherApp(Adw.Application):
    """GTK4 / Libadwaita Application wrapper for PineWeather."""

    def __init__(
        self,
        *,
        state_path: Optional[Path] = None,
        offline_only: bool = False,
        initial_bundle: Optional[WeatherBundle] = None,
    ) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._state_path = state_path
        self._offline_only = offline_only
        self._initial_bundle = initial_bundle
        self._window: Optional[PineWeatherWindow] = None

    def do_activate(self) -> None:
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        _load_css()
        if self._window is None:
            self._window = PineWeatherWindow(
                self,
                state_path=self._state_path,
                offline_only=self._offline_only,
                initial_bundle=self._initial_bundle,
            )
        self._window.present()

    def quit_cleanly(self) -> None:
        if self._window is not None:
            self._window.cleanup()
        self.quit()

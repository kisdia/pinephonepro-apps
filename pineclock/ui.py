"""Mobile-first GTK4 + Libadwaita UI for PineClock (World Globe, Alarms, Tasks, Stopwatch, Timer)."""

from __future__ import annotations

import math
import time
import zoneinfo
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID, APP_NAME
from .audio import ALARM_TONE_LABELS, ALARM_TONES, AlarmPlayer
from .globe_view import GlobeWidget
from .solar import day_phase, subsolar_point, sunrise_sunset
from .storage import (
    CITY_CATALOG,
    WEEKDAY_SHORT,
    AlarmItem,
    CityItem,
    ClockState,
    TaskItem,
    load_state,
    new_id,
    save_state,
)


def _format_hms(total_sec: int) -> str:
    s = max(0, int(total_sec))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def _format_sw(elapsed_sec: float) -> str:
    total_cs = max(0, int(round(elapsed_sec * 100.0)))
    m, rem_cs = divmod(total_cs, 6000)
    sec, cs = divmod(rem_cs, 100)
    return f"{m:02d}:{sec:02d}.{cs:02d}"


def _draw_ring_dial(
    _area: Gtk.DrawingArea,
    cr: cairo.Context,
    w: int,
    h: int,
    *,
    fraction: float,
    accent_rgb: tuple[float, float, float],
    active: bool,
) -> None:
    cx, cy = w / 2.0, h / 2.0
    radius = max(24.0, min(w, h) / 2.0 - 12.0)

    # Outer soft glow
    cr.set_line_width(10.0)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.08)
    cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
    cr.stroke()

    # Subtle clock ticks
    for idx in range(60):
        ang = -math.pi / 2.0 + idx * (2.0 * math.pi / 60.0)
        major = idx % 5 == 0
        r_in = radius - (9.0 if major else 5.0)
        r_out = radius - 1.0
        cr.set_line_width(1.8 if major else 0.9)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.28 if major else 0.12)
        cr.move_to(cx + r_in * math.cos(ang), cy + r_in * math.sin(ang))
        cr.line_to(cx + r_out * math.cos(ang), cy + r_out * math.sin(ang))
        cr.stroke()

    # Active sweep arc
    frac = max(0.0, min(1.0, fraction))
    if frac > 0.001:
        r, g, b = accent_rgb
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(7.5)
        cr.set_source_rgba(r, g, b, 0.95 if active else 0.65)
        start_a = -math.pi / 2.0
        cr.arc(cx, cy, radius, start_a, start_a + frac * 2.0 * math.pi)
        cr.stroke()


class PineClockWindow(Adw.ApplicationWindow):
    """360px responsive Clock application with 3D Day/Night Globe, Gentle Alarms, Tasks, Stopwatch & Timer."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        state_path: Optional[Path] = None,
        player: Optional[AlarmPlayer] = None,
    ) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.state_path = state_path
        self.state: ClockState = load_state(state_path)
        self.player = player or AlarmPlayer()

        self._cleaned_up = False
        self._tick_id: Optional[int] = None
        self._sw_tick_id: Optional[int] = None
        self._last_world_push_minute = ""
        self._fired_alarm_keys: set[str] = set()
        self._ringing_dialog: Optional[Adw.Dialog] = None
        self._ringing_alarm: Optional[AlarmItem] = None
        self._ring_prog_bar: Optional[Gtk.ProgressBar] = None
        self._ring_stage_lbl: Optional[Gtk.Label] = None

        # Tasks state
        self._task_filter = "all"
        self._suppress_task_filter = False
        self._task_filter_btns: Dict[str, Gtk.ToggleButton] = {}

        # Stopwatch state
        self._sw_running = False
        self._sw_accum = 0.0
        self._sw_start_mono = 0.0
        self._sw_laps: List[tuple[int, float, float]] = []  # (num, split, total)
        self._sw_last_lap_total = 0.0

        # Timer state
        self._tm_running = False
        self._tm_total_sec = float(self.state.timer_default_sec)
        self._tm_rem_sec = float(self.state.timer_default_sec)
        self._tm_last_mono = 0.0
        self._suppress_tm_spin = False

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pineclock-window")

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)

        self._render_cities()
        self._render_alarms()
        self._render_tasks()
        self._update_world_times(force_globe=True)
        self._update_sw_ui()
        self._update_tm_ui()

        self._tick_id = GLib.timeout_add_seconds(1, self._on_second_tick)

    def _save(self) -> None:
        save_state(self.state, self.state_path)

    def _clear_box(self, box: Gtk.Box) -> None:
        ch = box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            box.remove(ch)
            ch = nxt

    def _toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=msg))

    # ------------------------------------------------------------------
    # UI Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toast_overlay.set_child(tv)
        self.set_content(self.toast_overlay)

        header = Adw.HeaderBar()
        self.win_title = Adw.WindowTitle(title=APP_NAME, subtitle="World · Alarms · Tasks")
        header.set_title_widget(self.win_title)
        tv.add_top_bar(header)

        self.view_stack = Adw.ViewStack()
        self.view_stack.connect("notify::visible-child-name", self._on_tab_changed)
        tv.set_content(self.view_stack)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        tv.add_bottom_bar(self.switcher_bar)

        self._build_world_tab()
        self._build_alarms_tab()
        self._build_tasks_tab()
        self._build_stopwatch_tab()
        self._build_timer_tab()

    # -------------------- TAB 1: WORLD CLOCK & GLOBE --------------------
    def _build_world_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        # Compact Local Hero
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        hero.add_css_class("hero-card")
        hero_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        self.local_time_lbl = Gtk.Label(label="--:--:--", xalign=0)
        self.local_time_lbl.add_css_class("hero-clock")
        self.local_date_lbl = Gtk.Label(label="", xalign=0, ellipsize=3)
        self.local_date_lbl.add_css_class("dim-label")
        self.local_date_lbl.add_css_class("meta-line")
        hero_col.append(self.local_time_lbl)
        hero_col.append(self.local_date_lbl)

        self.reset_globe_btn = Gtk.Button(
            icon_name="view-restore-symbolic",
            tooltip_text="Reset Globe View",
        )
        self.reset_globe_btn.add_css_class("pill")
        self.reset_globe_btn.add_css_class("compact-icon")
        self.reset_globe_btn.set_valign(Gtk.Align.CENTER)
        self.reset_globe_btn.connect("clicked", lambda *_: self._on_reset_globe_view())

        add_city_btn = Gtk.Button(label="+ City")
        add_city_btn.add_css_class("suggested-action")
        add_city_btn.add_css_class("pill")
        add_city_btn.set_valign(Gtk.Align.CENTER)
        add_city_btn.connect("clicked", lambda *_: self.open_add_city_dialog())
        hero.append(hero_col)
        hero.append(self.reset_globe_btn)
        hero.append(add_city_btn)
        outer.append(hero)

        # 3D globe.gl WebGL World Globe
        self.globe = GlobeWidget()
        outer.append(self.globe)

        # Cities List
        self.cities_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.cities_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "world", "World", "globe-symbolic")

    # -------------------- TAB 2: ALARMS --------------------
    def _build_alarms_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        top_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_card.add_css_class("clock-card")
        self.next_alarm_lbl = Gtk.Label(label="No active alarms", xalign=0, hexpand=True, wrap=True)
        self.next_alarm_lbl.add_css_class("heading")
        add_btn = Gtk.Button(label="+ Alarm")
        add_btn.add_css_class("suggested-action")
        add_btn.add_css_class("pill")
        add_btn.connect("clicked", lambda *_: self.open_alarm_dialog(None))
        top_card.append(self.next_alarm_lbl)
        top_card.append(add_btn)
        outer.append(top_card)

        self.alarms_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.alarms_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "alarms", "Alarms", "alarm-symbolic")

    # -------------------- TAB 3: TASKS --------------------
    def _build_tasks_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        quick_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.task_quick_entry = Gtk.Entry(placeholder_text="Quick add task…", hexpand=True)
        self.task_quick_entry.connect("activate", lambda *_: self._quick_add_task())
        quick_add_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Task")
        quick_add_btn.add_css_class("suggested-action")
        quick_add_btn.connect("clicked", lambda *_: self._quick_add_task())
        detail_btn = Gtk.Button(label="Details", tooltip_text="New Task with Due Time & Notes")
        detail_btn.add_css_class("pill")
        detail_btn.connect("clicked", lambda *_: self.open_task_dialog(None))
        quick_row.append(self.task_quick_entry)
        quick_row.append(quick_add_btn)
        quick_row.append(detail_btn)
        outer.append(quick_row)

        fbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for key, lbl in (("all", "All"), ("active", "Active"), ("done", "Done")):
            btn = Gtk.ToggleButton(label=lbl, active=(key == "all"))
            btn.add_css_class("filter-chip")
            btn.connect("toggled", self._on_task_filter_toggled, key)
            self._task_filter_btns[key] = btn
            fbox.append(btn)
        self.task_progress_lbl = Gtk.Label(label="0/0", xalign=1, hexpand=True)
        self.task_progress_lbl.add_css_class("dim-label")
        self.task_progress_lbl.add_css_class("meta-line")
        fbox.append(self.task_progress_lbl)
        outer.append(fbox)

        self.task_prog_bar = Gtk.ProgressBar()
        outer.append(self.task_prog_bar)

        self.tasks_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.tasks_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "tasks", "Tasks", "view-list-symbolic")

    # -------------------- TAB 4: STOPWATCH --------------------
    def _build_stopwatch_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=12,
            margin_bottom=10,
            margin_start=12,
            margin_end=12,
        )

        dial_wrap = Gtk.Overlay(halign=Gtk.Align.CENTER)
        self.sw_dial = Gtk.DrawingArea(content_width=210, content_height=210)
        self.sw_dial.set_draw_func(self._draw_sw_dial)
        dial_wrap.set_child(self.sw_dial)

        self.sw_time_lbl = Gtk.Label(label="00:00.00")
        self.sw_time_lbl.add_css_class("big-dial-readout")
        self.sw_time_lbl.set_halign(Gtk.Align.CENTER)
        self.sw_time_lbl.set_valign(Gtk.Align.CENTER)
        dial_wrap.add_overlay(self.sw_time_lbl)
        outer.append(dial_wrap)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        self.sw_start_btn = Gtk.Button(label="Start")
        self.sw_start_btn.add_css_class("suggested-action")
        self.sw_start_btn.add_css_class("opt-pill")
        self.sw_start_btn.connect("clicked", lambda *_: self._toggle_stopwatch())

        self.sw_lap_btn = Gtk.Button(label="Lap")
        self.sw_lap_btn.add_css_class("opt-pill")
        self.sw_lap_btn.set_sensitive(False)
        self.sw_lap_btn.connect("clicked", lambda *_: self._record_lap())

        self.sw_reset_btn = Gtk.Button(label="Reset")
        self.sw_reset_btn.add_css_class("opt-pill")
        self.sw_reset_btn.set_sensitive(False)
        self.sw_reset_btn.connect("clicked", lambda *_: self._reset_stopwatch())

        btn_row.append(self.sw_start_btn)
        btn_row.append(self.sw_lap_btn)
        btn_row.append(self.sw_reset_btn)
        outer.append(btn_row)

        lap_hdr = Gtk.Label(label="Recorded Laps", xalign=0)
        lap_hdr.add_css_class("heading")
        outer.append(lap_hdr)

        self.sw_laps_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.sw_laps_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "stopwatch", "Stopwatch", "media-playback-start-symbolic")

    # -------------------- TAB 5: TIMER --------------------
    def _build_timer_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=10,
            margin_bottom=10,
            margin_start=12,
            margin_end=12,
        )

        dial_wrap = Gtk.Overlay(halign=Gtk.Align.CENTER)
        self.tm_dial = Gtk.DrawingArea(content_width=190, content_height=190)
        self.tm_dial.set_draw_func(self._draw_tm_dial)
        dial_wrap.set_child(self.tm_dial)

        self.tm_time_lbl = Gtk.Label(label=_format_hms(int(self._tm_rem_sec)))
        self.tm_time_lbl.add_css_class("big-dial-readout")
        self.tm_time_lbl.set_halign(Gtk.Align.CENTER)
        self.tm_time_lbl.set_valign(Gtk.Align.CENTER)
        dial_wrap.add_overlay(self.tm_time_lbl)
        outer.append(dial_wrap)

        # Quick presets (scrollable horizontally so min width stays <= 360px)
        pscr = Gtk.ScrolledWindow()
        pscr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        pscr.set_propagate_natural_height(True)
        pbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
        for lbl, sec in (("1m", 60), ("3m", 180), ("5m", 300), ("10m", 600), ("15m", 900), ("30m", 1800)):
            b = Gtk.Button(label=lbl)
            b.add_css_class("preset-chip")
            b.connect("clicked", lambda *_a, s=sec: self._set_timer_duration(s))
            pbox.append(b)
        pscr.set_child(pbox)
        outer.append(pscr)

        # H / M / S Steppers (vertical orientation fits cleanly in 360px portrait)
        spin_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
        h0, rem0 = divmod(int(self._tm_total_sec), 3600)
        m0, s0 = divmod(rem0, 60)
        self.tm_h_spin = Gtk.SpinButton.new_with_range(0, 23, 1)
        self.tm_m_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.tm_s_spin = Gtk.SpinButton.new_with_range(0, 59, 5)
        self.tm_h_spin.set_value(h0)
        self.tm_m_spin.set_value(m0)
        self.tm_s_spin.set_value(s0)
        for sp, unit in ((self.tm_h_spin, "h"), (self.tm_m_spin, "m"), (self.tm_s_spin, "s")):
            sp.set_orientation(Gtk.Orientation.VERTICAL)
            sp.set_width_chars(2)
            sp.connect("value-changed", self._on_tm_spin_changed)
            spin_row.append(sp)
            u_lbl = Gtk.Label(label=unit)
            u_lbl.add_css_class("dim-label")
            spin_row.append(u_lbl)
        outer.append(spin_row)

        # Completion Tone Selector
        tone_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tone_lbl = Gtk.Label(label="Completion Tone", xalign=0, hexpand=True)
        tone_lbl.add_css_class("dim-label")
        self.tm_tone_dd = Gtk.DropDown.new_from_strings([name for _, name, _ in ALARM_TONES])
        cur_idx = next((i for i, (tid, _, _) in enumerate(ALARM_TONES) if tid == self.state.timer_tone_id), 0)
        self.tm_tone_dd.set_selected(cur_idx)
        self.tm_tone_dd.connect("notify::selected", self._on_tm_tone_changed)
        tone_row.append(tone_lbl)
        tone_row.append(self.tm_tone_dd)
        outer.append(tone_row)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        self.tm_start_btn = Gtk.Button(label="Start")
        self.tm_start_btn.add_css_class("suggested-action")
        self.tm_start_btn.add_css_class("opt-pill")
        self.tm_start_btn.connect("clicked", lambda *_: self._toggle_timer())

        self.tm_plus_btn = Gtk.Button(label="+1m")
        self.tm_plus_btn.add_css_class("opt-pill")
        self.tm_plus_btn.connect("clicked", lambda *_: self._add_timer_minute())

        self.tm_reset_btn = Gtk.Button(label="Reset")
        self.tm_reset_btn.add_css_class("opt-pill")
        self.tm_reset_btn.connect("clicked", lambda *_: self._reset_timer())

        btn_row.append(self.tm_start_btn)
        btn_row.append(self.tm_plus_btn)
        btn_row.append(self.tm_reset_btn)
        outer.append(btn_row)

        self.view_stack.add_titled_with_icon(outer, "timer", "Timer", "preferences-system-time-symbolic")

    # ------------------------------------------------------------------
    # World Clock & Globe Management
    # ------------------------------------------------------------------
    def _on_tab_changed(self, *_args) -> None:
        self._sync_globe_pause()

    def _on_active_changed(self, *_args) -> None:
        self._sync_globe_pause()

    def _sync_globe_pause(self) -> None:
        on_world = self.view_stack.get_visible_child_name() == "world"
        should_pause = self._cleaned_up or (not on_world) or (not self.props.is_active)
        self.globe.set_paused(should_pause)

    def _on_reset_globe_view(self) -> None:
        self.globe.reset_view()
        self._toast("Globe view reset")

    def _city_time_info(self, city: CityItem, dt_utc: datetime) -> tuple[str, str, str, str, str, str]:
        try:
            tz = zoneinfo.ZoneInfo(city.tz)
        except Exception:
            tz = timezone.utc
        local_city = dt_utc.astimezone(tz)
        local_sys = dt_utc.astimezone()
        delta_h = (
            (local_city.utcoffset().total_seconds() if local_city.utcoffset() else 0.0)
            - (local_sys.utcoffset().total_seconds() if local_sys.utcoffset() else 0.0)
        ) / 3600.0
        diff_str = "Same time" if abs(delta_h) < 0.05 else f"{delta_h:+g}h"
        day_diff = (local_city.date() - local_sys.date()).days
        if day_diff == 1:
            diff_str += " · Tomorrow"
        elif day_diff == -1:
            diff_str += " · Yesterday"
        phase = day_phase(city.lat, city.lng, dt_utc)
        sr_s, ss_s = sunrise_sunset(city.lat, city.lng, dt_utc, city.tz)
        return local_city.strftime("%H:%M"), local_city.strftime("%a %b %d"), diff_str, phase, sr_s, ss_s

    def _update_world_times(self, *, force_globe: bool = False) -> None:
        now_local = datetime.now()
        self.local_time_lbl.set_text(now_local.strftime("%H:%M:%S"))
        self.local_date_lbl.set_text(now_local.strftime("%A, %d %B %Y · %Z"))

        dt_utc = datetime.now(timezone.utc)
        sun_lat, sun_lng = subsolar_point(dt_utc)

        globe_cities = []
        for city in self.state.cities:
            hhmm, date_s, diff_s, phase, sr_s, ss_s = self._city_time_info(city, dt_utc)
            globe_cities.append(
                {
                    "id": city.id,
                    "name": city.name,
                    "lat": city.lat,
                    "lng": city.lng,
                    "time": hhmm,
                    "phase": phase,
                    "is_home": city.is_home,
                }
            )
            lbls = getattr(self, "_city_row_labels", {}).get(city.id)
            if lbls is not None:
                icon = "☀" if phase == "day" else ("◐" if phase == "twilight" else "☾")
                lbls[0].set_text(f"{icon} {hhmm}")
                lbls[1].set_text(f"{date_s} · {diff_s}")
                lbls[2].set_text(f"↑ {sr_s}  ↓ {ss_s}")

        min_key = dt_utc.strftime("%Y-%m-%d %H:%M")
        if force_globe or min_key != self._last_world_push_minute:
            self._last_world_push_minute = min_key
            self.globe.update_world(globe_cities, sun_lat, sun_lng)

    def _render_cities(self) -> None:
        self._clear_box(self.cities_list)
        self._city_row_labels: Dict[str, tuple[Gtk.Label, Gtk.Label, Gtk.Label]] = {}
        dt_utc = datetime.now(timezone.utc)

        if not self.state.cities:
            empty = Gtk.Label(label="No cities added yet. Tap '+ City' to populate the globe.", xalign=0, wrap=True)
            empty.add_css_class("dim-label")
            self.cities_list.append(empty)
            return

        for idx, city in enumerate(self.state.cities):
            hhmm, date_s, diff_s, phase, sr_s, ss_s = self._city_time_info(city, dt_utc)
            icon = "☀" if phase == "day" else ("◐" if phase == "twilight" else "☾")

            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            card.add_css_class("clock-card")

            focus_btn = Gtk.Button()
            focus_btn.add_css_class("flat")
            focus_btn.add_css_class("compact-btn")
            focus_btn.set_hexpand(True)
            focus_btn.connect("clicked", lambda *_a, c=city: self.globe.focus_city(c.lat, c.lng, c.id))

            info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            home_mark = "★ " if city.is_home else ""
            name_lbl = Gtk.Label(label=f"{home_mark}{city.name}", xalign=0, ellipsize=3)
            name_lbl.add_css_class("heading")
            sub_lbl = Gtk.Label(label=f"{city.country or city.tz}", xalign=0, ellipsize=3)
            sub_lbl.add_css_class("dim-label")
            sub_lbl.add_css_class("meta-line")
            sun_lbl = Gtk.Label(label=f"↑ {sr_s}  ↓ {ss_s}", xalign=0, ellipsize=3)
            sun_lbl.add_css_class("sun-times")
            info_col.append(name_lbl)
            info_col.append(sub_lbl)
            info_col.append(sun_lbl)
            focus_btn.set_child(info_col)
            card.append(focus_btn)

            time_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            t_lbl = Gtk.Label(label=f"{icon} {hhmm}", xalign=1)
            t_lbl.add_css_class("city-clock-val")
            d_lbl = Gtk.Label(label=f"{date_s} · {diff_s}", xalign=1, ellipsize=3)
            d_lbl.add_css_class("dim-label")
            d_lbl.add_css_class("meta-line")
            time_col.append(t_lbl)
            time_col.append(d_lbl)
            card.append(time_col)
            self._city_row_labels[city.id] = (t_lbl, d_lbl, sun_lbl)

            up_b = Gtk.Button(icon_name="go-up-symbolic", tooltip_text="Move Up")
            up_b.add_css_class("flat")
            up_b.add_css_class("compact-icon")
            up_b.set_sensitive(idx > 0)
            up_b.connect("clicked", lambda *_a, i=idx: self._move_city(i, -1))

            del_b = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove City")
            del_b.add_css_class("flat")
            del_b.add_css_class("compact-icon")
            del_b.connect("clicked", lambda *_a, cid=city.id: self._remove_city(cid))

            home_b = Gtk.Button(
                icon_name="starred-symbolic" if city.is_home else "non-starred-symbolic",
                tooltip_text="Set Home City",
            )
            home_b.add_css_class("flat")
            home_b.add_css_class("compact-icon")
            home_b.connect("clicked", lambda *_a, cid=city.id: self._set_home_city(cid))

            act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            act_row.append(up_b)
            act_row.append(home_b)
            act_row.append(del_b)
            card.append(act_row)

            self.cities_list.append(card)

    def _move_city(self, idx: int, delta: int) -> None:
        j = idx + delta
        if 0 <= idx < len(self.state.cities) and 0 <= j < len(self.state.cities):
            self.state.cities[idx], self.state.cities[j] = self.state.cities[j], self.state.cities[idx]
            self._save()
            self._render_cities()
            self._update_world_times(force_globe=True)

    def _set_home_city(self, city_id: str) -> None:
        for c in self.state.cities:
            c.is_home = (c.id == city_id)
            if c.is_home:
                self.globe.focus_city(c.lat, c.lng, c.id)
        self._save()
        self._render_cities()
        self._update_world_times(force_globe=True)

    def _remove_city(self, city_id: str) -> None:
        self.state.cities = [c for c in self.state.cities if c.id != city_id]
        if self.state.cities and not any(c.is_home for c in self.state.cities):
            self.state.cities[0].is_home = True
        self._save()
        self._render_cities()
        self._update_world_times(force_globe=True)

    def open_add_city_dialog(self) -> None:
        dlg = Adw.Dialog(title="Add World City", content_width=340, content_height=460)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        c_btn = Gtk.Button(label="Close")
        c_btn.connect("clicked", lambda *_: dlg.close())
        hb.pack_start(c_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=10,
            margin_start=10,
            margin_end=10,
        )
        search = Gtk.SearchEntry(placeholder_text="Search 70+ cities or countries…")
        box.append(search)

        res_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(res_box)
        box.append(scr)

        # Custom city expander
        exp = Adw.ExpanderRow(title="Add Custom City Coordinates")
        cust_name = Adw.EntryRow(title="City Name")
        cust_tz = Adw.EntryRow(title="Timezone (e.g. Europe/Berlin)")
        cust_lat = Adw.EntryRow(title="Latitude (-90..90)")
        cust_lng = Adw.EntryRow(title="Longitude (-180..180)")
        cust_add = Gtk.Button(label="Add Custom City")
        cust_add.add_css_class("suggested-action")
        cust_add.add_css_class("pill")
        exp.add_row(cust_name)
        exp.add_row(cust_tz)
        exp.add_row(cust_lat)
        exp.add_row(cust_lng)
        exp.add_row(cust_add)
        grp = Adw.PreferencesGroup()
        grp.add(exp)
        box.append(grp)

        def add_city_entry(name: str, country: str, tz: str, lat: float, lng: float) -> None:
            self.state.cities.append(
                CityItem(
                    id=new_id("city"),
                    name=name,
                    country=country,
                    tz=tz,
                    lat=lat,
                    lng=lng,
                    is_home=(len(self.state.cities) == 0),
                )
            )
            self._save()
            self._render_cities()
            self._update_world_times(force_globe=True)
            self.globe.focus_city(lat, lng, self.state.cities[-1].id)
            self._toast(f"Added {name}")
            dlg.close()

        def populate_list() -> None:
            self._clear_box(res_box)
            q = search.get_text().strip().lower()
            existing = {c.name.lower() for c in self.state.cities}
            matches = [
                c for c in CITY_CATALOG
                if (not q or q in c[0].lower() or q in c[1].lower() or q in c[2].lower())
            ][:35]
            for name, country, tz, lat, lng in matches:
                row_btn = Gtk.Button()
                row_btn.add_css_class("clock-card")
                rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                lbl = Gtk.Label(label=f"{name} · {country}", xalign=0, hexpand=True, wrap=True)
                tz_l = Gtk.Label(label=tz.split("/")[-1].replace("_", " "), xalign=1)
                tz_l.add_css_class("dim-label")
                tz_l.add_css_class("meta-line")
                rbox.append(lbl)
                rbox.append(tz_l)
                row_btn.set_child(rbox)
                if name.lower() in existing:
                    row_btn.set_sensitive(False)
                row_btn.connect("clicked", lambda *_a, c=(name, country, tz, lat, lng): add_city_entry(*c))
                res_box.append(row_btn)

        def on_custom_add(*_a) -> None:
            name = cust_name.get_text().strip()
            tz = cust_tz.get_text().strip() or "UTC"
            if not name:
                self._toast("Enter a city name")
                return
            try:
                zoneinfo.ZoneInfo(tz)
                lat = float(cust_lat.get_text().strip() or "0")
                lng = float(cust_lng.get_text().strip() or "0")
            except Exception as exc:
                self._toast(f"Invalid timezone/coords: {exc}")
                return
            add_city_entry(name, "Custom", tz, max(-90.0, min(90.0, lat)), max(-180.0, min(180.0, lng)))

        cust_add.connect("clicked", on_custom_add)
        search.connect("search-changed", lambda *_: populate_list())
        populate_list()

        tv.set_content(box)
        dlg.set_child(tv)
        dlg.present(self)

    # ------------------------------------------------------------------
    # Alarms Management & Gentle Wake-Up
    # ------------------------------------------------------------------
    def _update_next_alarm_banner(self) -> None:
        now = datetime.now()
        soonest: Optional[tuple[datetime, AlarmItem]] = None
        for al in self.state.alarms:
            nxt = al.next_trigger(now)
            if nxt is not None and (soonest is None or nxt < soonest[0]):
                soonest = (nxt, al)
        if soonest is None:
            self.next_alarm_lbl.set_text("No active alarms")
            return
        delta = soonest[0] - now
        tot_min = max(1, int(delta.total_seconds() // 60))
        hrs, mins = divmod(tot_min, 60)
        when = f"{hrs}h {mins}m" if hrs else f"{mins}m"
        self.next_alarm_lbl.set_text(f"Next: {soonest[1].hour:02d}:{soonest[1].minute:02d} in {when}")

    def _render_alarms(self) -> None:
        self._clear_box(self.alarms_list)
        self._update_next_alarm_banner()

        if not self.state.alarms:
            lbl = Gtk.Label(label="No alarms configured. Tap '+ Alarm' to create one.", xalign=0, wrap=True)
            lbl.add_css_class("dim-label")
            self.alarms_list.append(lbl)
            return

        for al in sorted(self.state.alarms, key=lambda a: (a.hour, a.minute, a.label)):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            card.add_css_class("clock-card")

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            t_lbl = Gtk.Label(label=f"{al.hour:02d}:{al.minute:02d}", xalign=0)
            t_lbl.add_css_class("alarm-time")
            l_lbl = Gtk.Label(label=al.label, xalign=0, hexpand=True, wrap=True)
            l_lbl.add_css_class("heading")
            sw = Gtk.Switch(active=al.enabled, valign=Gtk.Align.CENTER)
            sw.connect("notify::active", self._on_alarm_toggled, al.id)
            top.append(t_lbl)
            top.append(l_lbl)
            top.append(sw)
            card.append(top)

            days_txt = "Every day" if len(al.days) == 7 else (", ".join(WEEKDAY_SHORT[d] for d in sorted(al.days)) if al.days else "Once")
            tone_name = ALARM_TONE_LABELS.get(al.tone_id, al.tone_id)
            gentle_txt = f"Gentle {al.gentle_duration_sec}s" if al.gentle_wake else "Instant"
            meta = Gtk.Label(
                label=f"{days_txt} · {tone_name} · {gentle_txt} · {al.max_volume_pct}%",
                xalign=0,
                wrap=True,
            )
            meta.add_css_class("dim-label")
            meta.add_css_class("meta-line")
            card.append(meta)

            act = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            edit_b = Gtk.Button(label="Edit")
            edit_b.add_css_class("pill")
            edit_b.connect("clicked", lambda *_a, item=al: self.open_alarm_dialog(item))

            test_b = Gtk.Button(label="Ring Test")
            test_b.add_css_class("flat")
            test_b.connect("clicked", lambda *_a, item=al: self._trigger_alarm_ring(item))

            del_b = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Alarm")
            del_b.add_css_class("flat")
            del_b.connect("clicked", lambda *_a, aid=al.id: self._delete_alarm(aid))

            act.append(edit_b)
            act.append(test_b)
            act.append(del_b)
            card.append(act)

            self.alarms_list.append(card)

    def _on_alarm_toggled(self, sw: Gtk.Switch, _pspec, alarm_id: str) -> None:
        for al in self.state.alarms:
            if al.id == alarm_id:
                al.enabled = sw.get_active()
                break
        self._save()
        self._update_next_alarm_banner()

    def _delete_alarm(self, alarm_id: str) -> None:
        self.state.alarms = [a for a in self.state.alarms if a.id != alarm_id]
        self._save()
        self._render_alarms()

    def open_alarm_dialog(self, existing: Optional[AlarmItem]) -> None:
        is_new = existing is None
        al = existing or AlarmItem(id=new_id("alarm"))
        dlg = Adw.Dialog(
            title="New Alarm" if is_new else "Edit Alarm",
            content_width=340,
            content_height=540,
        )
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: (self.player.stop(), dlg.close()))
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        hb.pack_start(cancel_btn)
        hb.pack_end(save_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=10,
            margin_bottom=14,
            margin_start=10,
            margin_end=10,
        )

        # Time pickers
        t_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        h_spin = Gtk.SpinButton.new_with_range(0, 23, 1)
        h_spin.set_value(al.hour)
        colon = Gtk.Label(label=":")
        colon.add_css_class("alarm-time")
        m_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        m_spin.set_value(al.minute)
        t_row.append(h_spin)
        t_row.append(colon)
        t_row.append(m_spin)
        box.append(t_row)

        lbl_entry = Gtk.Entry(text=al.label, placeholder_text="Alarm label")
        box.append(lbl_entry)

        # Weekday pills
        dbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, halign=Gtk.Align.CENTER)
        day_btns: Dict[int, Gtk.ToggleButton] = {}
        for idx, short in enumerate(WEEKDAY_SHORT):
            tb = Gtk.ToggleButton(label=short[0], active=(idx in al.days))
            tb.add_css_class("day-pill")
            day_btns[idx] = tb
            dbox.append(tb)
        box.append(dbox)

        # Tone picker + Preview
        tone_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        tone_card.add_css_class("clock-card")
        tone_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tone_title = Gtk.Label(label="Alarm Tone (10 built-in)", xalign=0, hexpand=True)
        tone_title.add_css_class("heading")
        tone_title.set_ellipsize(Pango.EllipsizeMode.END)
        preview_btn = Gtk.Button(label="▶ Preview")
        preview_btn.add_css_class("pill")
        tone_hdr.append(tone_title)
        tone_hdr.append(preview_btn)
        tone_card.append(tone_hdr)

        tone_dd = Gtk.DropDown.new_from_strings([name for _, name, _ in ALARM_TONES])
        sel_i = next((i for i, (tid, _, _) in enumerate(ALARM_TONES) if tid == al.tone_id), 0)
        tone_dd.set_selected(sel_i)
        tone_dd.set_hexpand(True)
        tone_card.append(tone_dd)

        tone_desc_lbl = Gtk.Label(
            label=ALARM_TONES[sel_i][2],
            xalign=0,
            wrap=True,
        )
        tone_desc_lbl.add_css_class("dim-label")
        tone_desc_lbl.add_css_class("meta-line")
        tone_dd.connect(
            "notify::selected",
            lambda dd, _p: tone_desc_lbl.set_label(ALARM_TONES[dd.get_selected()][2]),
        )
        tone_card.append(tone_desc_lbl)
        box.append(tone_card)

        # Gentle Wake-Up section
        gentle_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        gentle_card.add_css_class("clock-card")
        g_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        g_lbl_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        g_t = Gtk.Label(label="Gentle Wake-Up", xalign=0)
        g_t.add_css_class("heading")
        g_sub = Gtk.Label(
            label="Slowly ramps volume, brightness & tone harshness from whisper to full wake.",
            xalign=0,
            wrap=True,
        )
        g_sub.add_css_class("dim-label")
        g_sub.add_css_class("meta-line")
        g_lbl_box.append(g_t)
        g_lbl_box.append(g_sub)
        gentle_sw = Gtk.Switch(active=al.gentle_wake, valign=Gtk.Align.CENTER)
        g_top.append(g_lbl_box)
        g_top.append(gentle_sw)
        gentle_card.append(g_top)

        dur_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dur_lbl = Gtk.Label(label="Ramp Duration", xalign=0, hexpand=True)
        dur_lbl.add_css_class("dim-label")
        durations = [(30, "30s"), (60, "1m"), (120, "2m"), (180, "3m"), (300, "5m")]
        dur_dd = Gtk.DropDown.new_from_strings([d[1] for d in durations])
        d_idx = min(range(len(durations)), key=lambda i: abs(durations[i][0] - al.gentle_duration_sec))
        dur_dd.set_selected(d_idx)
        dur_row.append(dur_lbl)
        dur_row.append(dur_dd)
        gentle_card.append(dur_row)

        ramp_test_btn = Gtk.Button(label="▶ Test Gentle Ramp (12s)")
        ramp_test_btn.add_css_class("pill")
        gentle_card.append(ramp_test_btn)
        box.append(gentle_card)

        # Max Volume, Snooze, Vibrate
        vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vol_lbl = Gtk.Label(label="Max Volume", xalign=0)
        vol_lbl.add_css_class("dim-label")
        vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 20, 100, 5)
        vol_scale.set_value(al.max_volume_pct)
        vol_scale.set_hexpand(True)
        vol_row.append(vol_lbl)
        vol_row.append(vol_scale)
        box.append(vol_row)

        opts_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        opts_card.add_css_class("clock-card")

        snooze_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sn_lbl = Gtk.Label(label="Snooze (min)", xalign=0, hexpand=True)
        sn_lbl.add_css_class("dim-label")
        sn_spin = Gtk.SpinButton.new_with_range(1, 30, 1)
        sn_spin.set_value(al.snooze_min)
        snooze_row.append(sn_lbl)
        snooze_row.append(sn_spin)
        opts_card.append(snooze_row)

        vibrate_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vib_lbl = Gtk.Label(label="Vibrate", xalign=0, hexpand=True)
        vib_lbl.add_css_class("dim-label")
        vib_sw = Gtk.Switch(active=al.vibrate, valign=Gtk.Align.CENTER)
        vibrate_row.append(vib_lbl)
        vibrate_row.append(vib_sw)
        opts_card.append(vibrate_row)
        box.append(opts_card)

        preview_btn.connect(
            "clicked",
            lambda *_: self.player.preview_tone(
                ALARM_TONES[tone_dd.get_selected()][0],
                int(vol_scale.get_value()),
            ),
        )
        ramp_test_btn.connect(
            "clicked",
            lambda *_: self.player.test_gentle_ramp(
                ALARM_TONES[tone_dd.get_selected()][0],
                int(vol_scale.get_value()),
            ),
        )

        def on_save(*_a) -> None:
            self.player.stop()
            new_days = [d for d, b in day_btns.items() if b.get_active()]
            tid = ALARM_TONES[tone_dd.get_selected()][0]
            dur_s = durations[dur_dd.get_selected()][0]
            updated = AlarmItem(
                id=al.id,
                hour=int(h_spin.get_value()),
                minute=int(m_spin.get_value()),
                label=lbl_entry.get_text().strip() or "Alarm",
                enabled=True if is_new else al.enabled,
                days=new_days,
                tone_id=tid,
                gentle_wake=gentle_sw.get_active(),
                gentle_duration_sec=dur_s,
                max_volume_pct=int(vol_scale.get_value()),
                snooze_min=int(sn_spin.get_value()),
                vibrate=vib_sw.get_active(),
            )
            if is_new:
                self.state.alarms.append(updated)
            else:
                self.state.alarms = [updated if x.id == al.id else x for x in self.state.alarms]
            self._save()
            self._render_alarms()
            dlg.close()

        save_btn.connect("clicked", on_save)

        scr = Gtk.ScrolledWindow()
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(box)
        tv.set_content(scr)
        dlg.set_child(tv)
        dlg.present(self)

    def _trigger_alarm_ring(self, alarm: AlarmItem) -> None:
        if self._ringing_dialog is not None:
            return
        self._ringing_alarm = alarm

        dlg = Adw.Dialog(title="Alarm Ringing", content_width=330, content_height=300)
        dlg.set_can_close(False)
        self._ringing_dialog = dlg

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            margin_top=18,
            margin_bottom=18,
            margin_start=16,
            margin_end=16,
            valign=Gtk.Align.CENTER,
        )
        t_lbl = Gtk.Label(label=f"{alarm.hour:02d}:{alarm.minute:02d}", xalign=0.5)
        t_lbl.add_css_class("hero-clock")
        name_lbl = Gtk.Label(label=alarm.label, xalign=0.5, wrap=True)
        name_lbl.add_css_class("heading")
        tone_lbl = Gtk.Label(
            label=f"Tone: {ALARM_TONE_LABELS.get(alarm.tone_id, alarm.tone_id)}",
            xalign=0.5,
        )
        tone_lbl.add_css_class("dim-label")

        self._ring_stage_lbl = Gtk.Label(
            label="Gentle Wake: Whisper Dawn…" if alarm.gentle_wake else "Full Wake Tone",
            xalign=0.5,
        )
        self._ring_prog_bar = Gtk.ProgressBar(fraction=0.05 if alarm.gentle_wake else 1.0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        snooze_btn = Gtk.Button(label=f"Snooze +{alarm.snooze_min}m")
        snooze_btn.add_css_class("opt-pill")
        dismiss_btn = Gtk.Button(label="Dismiss")
        dismiss_btn.add_css_class("suggested-action")
        dismiss_btn.add_css_class("opt-pill")

        def close_ring() -> None:
            self.player.stop()
            if self._ringing_dialog is not None:
                d = self._ringing_dialog
                self._ringing_dialog = None
                self._ringing_alarm = None
                d.force_close()

        def on_snooze(*_a) -> None:
            sn_dt = datetime.now() + timedelta(minutes=alarm.snooze_min)
            self.state.alarms.append(
                AlarmItem(
                    id=new_id("snooze"),
                    hour=sn_dt.hour,
                    minute=sn_dt.minute,
                    label=f"Snooze: {alarm.label}",
                    enabled=True,
                    days=[],
                    tone_id=alarm.tone_id,
                    gentle_wake=alarm.gentle_wake,
                    gentle_duration_sec=max(30, alarm.gentle_duration_sec // 2),
                    max_volume_pct=alarm.max_volume_pct,
                    snooze_min=alarm.snooze_min,
                    vibrate=alarm.vibrate,
                )
            )
            self._save()
            self._render_alarms()
            close_ring()
            self._toast(f"Snoozed until {sn_dt.strftime('%H:%M')}")

        def on_dismiss(*_a) -> None:
            if not alarm.days or alarm.id.startswith("snooze-"):
                if alarm.id.startswith("snooze-"):
                    self.state.alarms = [x for x in self.state.alarms if x.id != alarm.id]
                else:
                    alarm.enabled = False
                self._save()
                self._render_alarms()
            close_ring()

        snooze_btn.connect("clicked", on_snooze)
        dismiss_btn.connect("clicked", on_dismiss)
        btn_row.append(snooze_btn)
        btn_row.append(dismiss_btn)

        for w in (t_lbl, name_lbl, tone_lbl, self._ring_stage_lbl, self._ring_prog_bar, btn_row):
            box.append(w)

        def on_prog(p: float) -> None:
            def ui_up() -> bool:
                if self._ringing_dialog is None or self._ring_prog_bar is None or self._ring_stage_lbl is None:
                    return False
                self._ring_prog_bar.set_fraction(max(0.05, min(1.0, p)))
                if not alarm.gentle_wake or p >= 0.85:
                    self._ring_stage_lbl.set_text("Gentle Wake: Full Wake Intensity (100%)")
                elif p >= 0.45:
                    self._ring_stage_lbl.set_text(f"Gentle Wake: Rising Brightness ({int(p * 100)}%)")
                else:
                    self._ring_stage_lbl.set_text(f"Gentle Wake: Whisper Dawn ({int(p * 100)}%)")
                return False

            GLib.idle_add(ui_up)

        self.player.start_alarm(
            alarm.tone_id,
            gentle_wake=alarm.gentle_wake,
            gentle_duration_sec=alarm.gentle_duration_sec,
            max_volume_pct=alarm.max_volume_pct,
            vibrate=alarm.vibrate,
            on_progress=on_prog,
        )
        dlg.set_child(box)
        dlg.present(self)

    # ------------------------------------------------------------------
    # Tasks Management
    # ------------------------------------------------------------------
    def _on_task_filter_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if self._suppress_task_filter:
            return
        if not btn.get_active():
            if self._task_filter == key:
                self._suppress_task_filter = True
                btn.set_active(True)
                self._suppress_task_filter = False
            return
        self._suppress_task_filter = True
        for k, b in self._task_filter_btns.items():
            b.set_active(k == key)
        self._suppress_task_filter = False
        self._task_filter = key
        self._render_tasks()

    def _quick_add_task(self) -> None:
        title = self.task_quick_entry.get_text().strip()
        if not title:
            return
        self.task_quick_entry.set_text("")
        self.state.tasks.insert(
            0,
            TaskItem(
                id=new_id("task"),
                title=title,
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            ),
        )
        self._save()
        self._render_tasks()

    def _render_tasks(self) -> None:
        self._clear_box(self.tasks_list)
        total = len(self.state.tasks)
        done_n = sum(1 for t in self.state.tasks if t.done)
        self.task_progress_lbl.set_text(f"{done_n}/{total} done")
        self.task_prog_bar.set_fraction((done_n / total) if total else 0.0)

        filtered = [
            t for t in self.state.tasks
            if self._task_filter == "all"
            or (self._task_filter == "active" and not t.done)
            or (self._task_filter == "done" and t.done)
        ]
        prio_order = {"high": 0, "normal": 1, "low": 2}
        filtered.sort(key=lambda t: (1 if t.done else 0, prio_order.get(t.priority, 1), t.due_time or "99:99"))

        if not filtered:
            msg = "No tasks here. Add one above!" if total == 0 else f"No {self._task_filter} tasks."
            lbl = Gtk.Label(label=msg, xalign=0, wrap=True)
            lbl.add_css_class("dim-label")
            self.tasks_list.append(lbl)
            return

        for task in filtered:
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            card.add_css_class("clock-card")

            chk = Gtk.CheckButton(active=task.done, valign=Gtk.Align.CENTER)
            chk.connect("toggled", self._on_task_done_toggled, task.id)
            card.append(chk)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            t_lbl = Gtk.Label(label=task.title, xalign=0, wrap=True)
            t_lbl.add_css_class("task-done" if task.done else "heading")
            col.append(t_lbl)

            meta_parts = [task.priority.upper()]
            if task.due_time:
                meta_parts.append(f"Due {task.due_time}")
            if task.remind:
                meta_parts.append("Remind ON")
            if task.notes:
                meta_parts.append(task.notes[:60])
            m_lbl = Gtk.Label(label=" · ".join(meta_parts), xalign=0, wrap=True)
            m_lbl.add_css_class("dim-label")
            m_lbl.add_css_class("meta-line")
            col.append(m_lbl)
            card.append(col)

            edit_b = Gtk.Button(icon_name="document-edit-symbolic", tooltip_text="Edit Task")
            edit_b.add_css_class("flat")
            edit_b.connect("clicked", lambda *_a, it=task: self.open_task_dialog(it))

            del_b = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Task")
            del_b.add_css_class("flat")
            del_b.connect("clicked", lambda *_a, tid=task.id: self._delete_task(tid))

            card.append(edit_b)
            card.append(del_b)
            self.tasks_list.append(card)

    def _on_task_done_toggled(self, chk: Gtk.CheckButton, task_id: str) -> None:
        for t in self.state.tasks:
            if t.id == task_id:
                t.done = chk.get_active()
                break
        self._save()
        self._render_tasks()

    def _delete_task(self, task_id: str) -> None:
        self.state.tasks = [t for t in self.state.tasks if t.id != task_id]
        self._save()
        self._render_tasks()

    def open_task_dialog(self, existing: Optional[TaskItem]) -> None:
        is_new = existing is None
        task = existing or TaskItem(id=new_id("task"))
        dlg = Adw.Dialog(title="New Task" if is_new else "Edit Task", content_width=340, content_height=420)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        c_btn = Gtk.Button(label="Cancel")
        c_btn.connect("clicked", lambda *_: dlg.close())
        s_btn = Gtk.Button(label="Save")
        s_btn.add_css_class("suggested-action")
        hb.pack_start(c_btn)
        hb.pack_end(s_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=12,
            margin_bottom=14,
            margin_start=12,
            margin_end=12,
        )
        title_e = Gtk.Entry(text=task.title, placeholder_text="Task title")
        notes_e = Gtk.Entry(text=task.notes, placeholder_text="Notes (optional)")
        due_e = Gtk.Entry(text=task.due_time, placeholder_text="Due time HH:MM (optional)")

        prio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prio_lbl = Gtk.Label(label="Priority", xalign=0, hexpand=True)
        prio_lbl.add_css_class("dim-label")
        prios = ["low", "normal", "high"]
        prio_dd = Gtk.DropDown.new_from_strings(["Low", "Normal", "High"])
        prio_dd.set_selected(prios.index(task.priority) if task.priority in prios else 1)
        prio_row.append(prio_lbl)
        prio_row.append(prio_dd)

        rem_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rem_lbl = Gtk.Label(label="Chime Reminder at Due Time", xalign=0, hexpand=True)
        rem_lbl.add_css_class("dim-label")
        rem_sw = Gtk.Switch(active=task.remind, valign=Gtk.Align.CENTER)
        rem_row.append(rem_lbl)
        rem_row.append(rem_sw)

        for w in (title_e, notes_e, due_e, prio_row, rem_row):
            box.append(w)

        def on_save(*_a) -> None:
            t_txt = title_e.get_text().strip()
            if not t_txt:
                self._toast("Task title cannot be empty")
                return
            due_txt = due_e.get_text().strip()
            if due_txt:
                try:
                    parts = due_txt.split(":")
                    if len(parts) != 2 or not (0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59):
                        raise ValueError()
                    due_txt = f"{int(parts[0]):02d}:{int(parts[1]):02d}"
                except Exception:
                    self._toast("Use HH:MM format for due time (e.g. 14:30)")
                    return
            updated = TaskItem(
                id=task.id,
                title=t_txt,
                notes=notes_e.get_text().strip(),
                due_date=task.due_date,
                due_time=due_txt,
                priority=prios[prio_dd.get_selected()],
                done=False if is_new else task.done,
                remind=rem_sw.get_active(),
                notified_date="",
                created_at=task.created_at or datetime.now().strftime("%Y-%m-%d %H:%M"),
            )
            if is_new:
                self.state.tasks.insert(0, updated)
            else:
                self.state.tasks = [updated if x.id == task.id else x for x in self.state.tasks]
            self._save()
            self._render_tasks()
            dlg.close()

        s_btn.connect("clicked", on_save)
        tv.set_content(box)
        dlg.set_child(tv)
        dlg.present(self)

    # ------------------------------------------------------------------
    # Stopwatch
    # ------------------------------------------------------------------
    def _sw_elapsed(self) -> float:
        if self._sw_running:
            return self._sw_accum + max(0.0, time.monotonic() - self._sw_start_mono)
        return self._sw_accum

    def _draw_sw_dial(self, area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        sec_frac = (self._sw_elapsed() % 60.0) / 60.0
        _draw_ring_dial(area, cr, w, h, fraction=sec_frac, accent_rgb=(0.22, 0.74, 0.97), active=self._sw_running)

    def _toggle_stopwatch(self) -> None:
        if self._sw_running:
            self._sw_accum = self._sw_elapsed()
            self._sw_running = False
            if self._sw_tick_id is not None:
                GLib.source_remove(self._sw_tick_id)
                self._sw_tick_id = None
        else:
            self._sw_start_mono = time.monotonic()
            self._sw_running = True
            if self._sw_tick_id is None:
                self._sw_tick_id = GLib.timeout_add(50, self._on_sw_tick)
        self._update_sw_ui()

    def _on_sw_tick(self) -> bool:
        if self._cleaned_up or not self._sw_running:
            self._sw_tick_id = None
            return False
        self._update_sw_ui()
        return True

    def _record_lap(self) -> None:
        total = self._sw_elapsed()
        if total <= 0.0:
            return
        split = max(0.0, total - self._sw_last_lap_total)
        self._sw_last_lap_total = total
        self._sw_laps.insert(0, (len(self._sw_laps) + 1, split, total))
        self._render_laps()

    def _reset_stopwatch(self) -> None:
        if self._sw_running:
            self._toggle_stopwatch()
        self._sw_accum = 0.0
        self._sw_last_lap_total = 0.0
        self._sw_laps.clear()
        self._render_laps()
        self._update_sw_ui()

    def _update_sw_ui(self) -> None:
        el = self._sw_elapsed()
        self.sw_time_lbl.set_text(_format_sw(el))
        self.sw_start_btn.set_label("Pause" if self._sw_running else ("Resume" if el > 0 else "Start"))
        self.sw_lap_btn.set_sensitive(self._sw_running)
        self.sw_reset_btn.set_sensitive(el > 0 or bool(self._sw_laps))
        self.sw_dial.queue_draw()

    def _render_laps(self) -> None:
        self._clear_box(self.sw_laps_list)
        if not self._sw_laps:
            return
        fastest = min(l[1] for l in self._sw_laps) if len(self._sw_laps) >= 2 else -1.0
        slowest = max(l[1] for l in self._sw_laps) if len(self._sw_laps) >= 2 else -1.0
        for num, split, total in self._sw_laps:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("clock-card")
            n_lbl = Gtk.Label(label=f"Lap {num}", xalign=0, hexpand=True)
            if abs(split - fastest) < 1e-6:
                n_lbl.add_css_class("lap-fast")
                n_lbl.set_text(f"Lap {num} (Fastest)")
            elif abs(split - slowest) < 1e-6:
                n_lbl.add_css_class("lap-slow")
                n_lbl.set_text(f"Lap {num} (Slowest)")
            s_lbl = Gtk.Label(label=f"+{_format_sw(split)}", xalign=1)
            t_lbl = Gtk.Label(label=_format_sw(total), xalign=1)
            t_lbl.add_css_class("dim-label")
            row.append(n_lbl)
            row.append(s_lbl)
            row.append(t_lbl)
            self.sw_laps_list.append(row)

    # ------------------------------------------------------------------
    # Timer
    # ------------------------------------------------------------------
    def _draw_tm_dial(self, area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        frac = (self._tm_rem_sec / self._tm_total_sec) if self._tm_total_sec > 0 else 0.0
        _draw_ring_dial(area, cr, w, h, fraction=frac, accent_rgb=(0.20, 0.78, 0.35), active=self._tm_running)

    def _set_timer_duration(self, sec: int) -> None:
        self._tm_running = False
        self._tm_total_sec = float(max(5, sec))
        self._tm_rem_sec = float(max(5, sec))
        self.state.timer_default_sec = int(self._tm_total_sec)
        self._save()

        h, rem = divmod(int(self._tm_total_sec), 3600)
        m, s = divmod(rem, 60)
        self._suppress_tm_spin = True
        try:
            self.tm_h_spin.set_value(h)
            self.tm_m_spin.set_value(m)
            self.tm_s_spin.set_value(s)
        finally:
            self._suppress_tm_spin = False
        self._update_tm_ui()

    def _on_tm_spin_changed(self, *_args) -> None:
        if self._suppress_tm_spin or self._tm_running:
            return
        total = (
            int(self.tm_h_spin.get_value()) * 3600
            + int(self.tm_m_spin.get_value()) * 60
            + int(self.tm_s_spin.get_value())
        )
        if total >= 5:
            self._tm_total_sec = float(total)
            self._tm_rem_sec = float(total)
            self.state.timer_default_sec = total
            self._save()
            self._update_tm_ui()

    def _on_tm_tone_changed(self, dd: Gtk.DropDown, _pspec) -> None:
        idx = dd.get_selected()
        if 0 <= idx < len(ALARM_TONES):
            self.state.timer_tone_id = ALARM_TONES[idx][0]
            self._save()

    def _toggle_timer(self) -> None:
        if self._tm_running:
            self._tm_running = False
        else:
            if self._tm_rem_sec <= 0.5:
                self._tm_rem_sec = self._tm_total_sec
            self._tm_last_mono = time.monotonic()
            self._tm_running = True
        self._update_tm_ui()

    def _add_timer_minute(self) -> None:
        self._tm_total_sec += 60.0
        self._tm_rem_sec += 60.0
        self._update_tm_ui()

    def _reset_timer(self) -> None:
        self._tm_running = False
        self._tm_rem_sec = self._tm_total_sec
        self._update_tm_ui()

    def _update_tm_ui(self) -> None:
        self.tm_time_lbl.set_text(_format_hms(int(math.ceil(self._tm_rem_sec))))
        self.tm_start_btn.set_label("Pause" if self._tm_running else "Start")
        self.tm_dial.queue_draw()

    def _trigger_timer_done(self) -> None:
        self._tm_running = False
        self._tm_rem_sec = 0.0
        self._update_tm_ui()
        timer_alarm = AlarmItem(
            id="timer-done",
            hour=datetime.now().hour,
            minute=datetime.now().minute,
            label="Timer Complete!",
            enabled=True,
            days=[],
            tone_id=self.state.timer_tone_id,
            gentle_wake=False,
            gentle_duration_sec=10,
            max_volume_pct=85,
            snooze_min=5,
            vibrate=True,
        )
        self._trigger_alarm_ring(timer_alarm)

    # ------------------------------------------------------------------
    # 1-Second Global Scheduler
    # ------------------------------------------------------------------
    def _on_second_tick(self) -> bool:
        if self._cleaned_up:
            self._tick_id = None
            return False

        self._update_world_times(force_globe=False)

        if self._tm_running:
            now_m = time.monotonic()
            dt = max(0.0, now_m - self._tm_last_mono)
            self._tm_last_mono = now_m
            self._tm_rem_sec = max(0.0, self._tm_rem_sec - dt)
            self._update_tm_ui()
            if self._tm_rem_sec <= 0.0:
                self._trigger_timer_done()

        now = datetime.now()
        min_stamp = now.strftime("%Y-%m-%d %H:%M")
        wd = now.weekday()

        for al in list(self.state.alarms):
            if not al.enabled:
                continue
            if al.hour == now.hour and al.minute == now.minute:
                if not al.days or wd in al.days:
                    key = f"{al.id}:{min_stamp}"
                    if key not in self._fired_alarm_keys:
                        self._fired_alarm_keys.add(key)
                        self._trigger_alarm_ring(al)

        today_str = now.strftime("%Y-%m-%d")
        hhmm_now = now.strftime("%H:%M")
        changed_tasks = False
        for t in self.state.tasks:
            if not t.done and t.remind and t.due_time == hhmm_now and t.notified_date != today_str:
                t.notified_date = today_str
                changed_tasks = True
                self.player.preview_tone("crystal_marimba", 70)
                self._toast(f"Task Reminder: {t.title}")
        if changed_tasks:
            self._save()

        return True

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._sw_running = False
        self._tm_running = False
        self.player.stop()
        if self._tick_id is not None:
            try:
                GLib.source_remove(self._tick_id)
            except Exception:
                pass
            self._tick_id = None
        if self._sw_tick_id is not None:
            try:
                GLib.source_remove(self._sw_tick_id)
            except Exception:
                pass
            self._sw_tick_id = None
        self.globe.shutdown()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineClockApp(Adw.Application):
    """Single-instance GTK4/Libadwaita PineClock application."""

    def __init__(self, state_path: Optional[Path] = None, player: Optional[AlarmPlayer] = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._state_path = state_path
        self._player = player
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
            win = PineClockWindow(self, state_path=self._state_path, player=self._player)
        win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineClockWindow):
            win.cleanup()
        self.quit()

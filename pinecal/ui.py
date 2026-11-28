"""GTK4 + Libadwaita UI for PineCal."""

from __future__ import annotations

import datetime as dt
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .caldav_client import (
    CalDAVClient,
    build_vevent_ics,
    expand_events_in_range,
)
from .config import CalDAVConfig, load_config, normalize_server_url, save_config
from .db import LOCAL_CALENDAR_HREF, CalendarDatabase

APP_ID = "org.pinephone.PineCal"

REPEAT_LABELS = ["Does not repeat", "Daily", "Weekly", "Monthly", "Yearly"]
REPEAT_RULES = ["", "FREQ=DAILY", "FREQ=WEEKLY", "FREQ=MONTHLY", "FREQ=YEARLY"]


class PineCalWindow(Adw.ApplicationWindow):
    """Main mobile-first Nextcloud CalDAV + local calendar window."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="PineCal")
        self.set_default_size(360, 680)

        self.db = CalendarDatabase()
        self.db.ensure_local_calendar()
        self.cfg: CalDAVConfig = load_config()
        self.selected_date: dt.date = dt.date.today()
        self._busy = False
        self._cal_sync_guard = False

        self._install_actions()
        self._build_ui()
        self._refresh_all_views()

        if self.cfg.server_url and self.cfg.username and self.cfg.password:
            GLib.idle_add(self._trigger_sync)

    def _install_actions(self) -> None:
        act_today = Gio.SimpleAction.new("jump-today", None)
        act_today.connect("activate", lambda *_: self._jump_to_today())
        self.add_action(act_today)

        act_sync = Gio.SimpleAction.new("sync-now", None)
        act_sync.connect("activate", lambda *_: self._trigger_sync())
        self.add_action(act_sync)

        act_settings = Gio.SimpleAction.new("open-settings", None)
        act_settings.connect("activate", lambda *_: self._open_settings_dialog())
        self.add_action(act_settings)

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        header = Adw.HeaderBar()
        self.win_title = Adw.WindowTitle(title="PineCal", subtitle=self._subtitle_text())
        header.set_title_widget(self.win_title)

        self.sync_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.sync_btn.set_tooltip_text("Sync Nextcloud CalDAV")
        self.sync_btn.connect("clicked", lambda *_: self._trigger_sync())
        header.pack_start(self.sync_btn)

        self.sync_spinner = Gtk.Spinner()
        self.sync_spinner.set_visible(False)
        header.pack_start(self.sync_spinner)

        add_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add_btn.set_tooltip_text("New Event")
        add_btn.add_css_class("suggested-action")
        add_btn.connect("clicked", lambda *_: self._open_event_dialog(None))
        header.pack_end(add_btn)

        menu = Gio.Menu()
        menu.append("Jump to Today", "win.jump-today")
        menu.append("Sync Nextcloud Now", "win.sync-now")
        menu.append("Nextcloud & Calendars", "win.open-settings")
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        header.pack_end(menu_btn)

        toolbar_view.add_top_bar(header)

        self.view_stack = Adw.ViewStack()
        self.view_stack.add_titled_with_icon(
            self._build_today_page(), "today", "Today", "view-list-symbolic"
        )
        self.view_stack.add_titled_with_icon(
            self._build_month_page(), "month", "Month", "x-office-calendar-symbolic"
        )
        self.view_stack.add_titled_with_icon(
            self._build_agenda_page(), "agenda", "Agenda", "view-agenda-symbolic"
        )
        toolbar_view.set_content(self.view_stack)

        switcher_bar = Adw.ViewSwitcherBar()
        switcher_bar.set_stack(self.view_stack)
        switcher_bar.set_reveal(True)
        toolbar_view.add_bottom_bar(switcher_bar)

    def _subtitle_text(self) -> str:
        if self.cfg.server_url and self.cfg.username:
            return self.cfg.username
        if self.cfg.server_url:
            return "Tap menu to sign in"
        return "Local + Nextcloud CalDAV"

    # ── Today View ──────────────────────────────────────────────────────

    def _build_today_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(14)
        box.set_margin_start(10)
        box.set_margin_end(10)

        if not (self.cfg.username and self.cfg.password):
            self.setup_banner = Adw.Banner(
                title="Connect Nextcloud CalDAV to sync your calendars"
            )
            self.setup_banner.set_button_label("Connect")
            self.setup_banner.set_revealed(True)
            self.setup_banner.connect("button-clicked", lambda *_: self._open_settings_dialog())
            box.append(self.setup_banner)
        else:
            self.setup_banner = None

        self.today_heading = Gtk.Label()
        self.today_heading.set_halign(Gtk.Align.START)
        self.today_heading.add_css_class("cal-header-day")
        box.append(self.today_heading)

        self.today_listbox = self._make_event_listbox()
        box.append(self.today_listbox)

        self.today_empty_lbl = Gtk.Label(label="No events scheduled for today.")
        self.today_empty_lbl.add_css_class("event-meta")
        self.today_empty_lbl.set_halign(Gtk.Align.START)
        self.today_empty_lbl.set_visible(False)
        box.append(self.today_empty_lbl)

        upcoming_lbl = Gtk.Label(label="Next 7 Days")
        upcoming_lbl.set_halign(Gtk.Align.START)
        upcoming_lbl.add_css_class("cal-header-day")
        box.append(upcoming_lbl)

        self.week_listbox = self._make_event_listbox()
        box.append(self.week_listbox)

        scroll.set_child(box)
        return scroll

    # ── Month View ──────────────────────────────────────────────────────

    def _build_month_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(14)
        box.set_margin_start(10)
        box.set_margin_end(10)

        self.calendar_widget = Gtk.Calendar()
        self.calendar_widget.add_css_class("month-cal")
        self.calendar_widget.connect("day-selected", self._on_calendar_day_selected)
        self.calendar_widget.connect("next-month", self._on_calendar_month_nav)
        self.calendar_widget.connect("prev-month", self._on_calendar_month_nav)
        self.calendar_widget.connect("next-year", self._on_calendar_month_nav)
        self.calendar_widget.connect("prev-year", self._on_calendar_month_nav)
        box.append(self.calendar_widget)

        self.month_day_heading = Gtk.Label()
        self.month_day_heading.set_halign(Gtk.Align.START)
        self.month_day_heading.add_css_class("cal-header-day")
        box.append(self.month_day_heading)

        self.month_listbox = self._make_event_listbox()
        box.append(self.month_listbox)

        self.month_empty_lbl = Gtk.Label(label="No events on this day.")
        self.month_empty_lbl.add_css_class("event-meta")
        self.month_empty_lbl.set_halign(Gtk.Align.START)
        self.month_empty_lbl.set_visible(False)
        box.append(self.month_empty_lbl)

        scroll.set_child(box)
        return scroll

    # ── Agenda View ─────────────────────────────────────────────────────

    def _build_agenda_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(14)
        box.set_margin_start(10)
        box.set_margin_end(10)

        hdr = Gtk.Label(label="Upcoming 30 Days")
        hdr.set_halign(Gtk.Align.START)
        hdr.add_css_class("cal-header-day")
        box.append(hdr)

        self.agenda_listbox = self._make_event_listbox()
        box.append(self.agenda_listbox)

        self.agenda_empty_lbl = Gtk.Label(label="Nothing scheduled in the next 30 days.")
        self.agenda_empty_lbl.add_css_class("event-meta")
        self.agenda_empty_lbl.set_halign(Gtk.Align.START)
        self.agenda_empty_lbl.set_visible(False)
        box.append(self.agenda_empty_lbl)

        scroll.set_child(box)
        return scroll

    def _make_event_listbox(self) -> Gtk.ListBox:
        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        lb.add_css_class("boxed-list")
        lb.connect("row-activated", self._on_event_row_activated)
        return lb

    # ── Data Refresh ────────────────────────────────────────────────────

    def _jump_to_today(self) -> None:
        today = dt.date.today()
        self.selected_date = today
        self._cal_sync_guard = True
        try:
            gdt = GLib.DateTime.new_local(today.year, today.month, today.day, 0, 0, 0)
            if gdt is not None:
                self.calendar_widget.select_day(gdt)
        finally:
            self._cal_sync_guard = False
        self._refresh_all_views()
        self.view_stack.set_visible_child_name("today")

    def _on_calendar_day_selected(self, cal: Gtk.Calendar) -> None:
        if self._cal_sync_guard:
            return
        gdt = cal.get_date()
        self.selected_date = dt.date(gdt.get_year(), gdt.get_month(), gdt.get_day_of_month())
        self._refresh_month_view()

    def _on_calendar_month_nav(self, _cal: Gtk.Calendar) -> None:
        GLib.idle_add(self._refresh_month_marks)

    def _refresh_all_views(self) -> None:
        self.win_title.set_subtitle(self._subtitle_text())
        if self.setup_banner is not None:
            self.setup_banner.set_revealed(not (self.cfg.username and self.cfg.password))

        raw_events = self.db.get_all_enabled_events()
        today = dt.date.today()

        # Today tab
        self.today_heading.set_text(today.strftime("Today — %a, %b %d"))
        today_occs = expand_events_in_range(raw_events, today, today)
        self._fill_event_list(self.today_listbox, today_occs, show_date=False)
        self.today_empty_lbl.set_visible(not today_occs)

        week_end = today + dt.timedelta(days=7)
        week_occs = expand_events_in_range(raw_events, today + dt.timedelta(days=1), week_end)
        self._fill_event_list(self.week_listbox, week_occs, show_date=True)

        # Month tab
        self._refresh_month_view(raw_events)

        # Agenda tab (30 days)
        agenda_end = today + dt.timedelta(days=30)
        agenda_occs = expand_events_in_range(raw_events, today, agenda_end)
        self._fill_event_list(self.agenda_listbox, agenda_occs, show_date=True)
        self.agenda_empty_lbl.set_visible(not agenda_occs)

    def _refresh_month_marks(self) -> bool:
        raw_events = self.db.get_all_enabled_events()
        gdt = self.calendar_widget.get_date()
        year, month = gdt.get_year(), gdt.get_month()
        first_day = dt.date(year, month, 1)
        if month == 12:
            last_day = dt.date(year, 12, 31)
        else:
            last_day = dt.date(year, month + 1, 1) - dt.timedelta(days=1)

        month_occs = expand_events_in_range(raw_events, first_day, last_day)
        self.calendar_widget.clear_marks()
        for occ in month_occs:
            d_cur = max(occ["occ_start"].date(), first_day)
            end_d = occ["occ_end"].date()
            if not occ.get("all_day") and occ["occ_end"].time() == dt.time.min and end_d > d_cur:
                end_d -= dt.timedelta(days=1)
            elif occ.get("all_day") and end_d > d_cur:
                end_d -= dt.timedelta(days=1)
            d_lim = min(end_d, last_day)
            while d_cur <= d_lim:
                self.calendar_widget.mark_day(d_cur.day)
                d_cur += dt.timedelta(days=1)
        return False

    def _refresh_month_view(self, raw_events: Optional[List[Dict[str, Any]]] = None) -> None:
        if raw_events is None:
            raw_events = self.db.get_all_enabled_events()
        self._refresh_month_marks()
        self.month_day_heading.set_text(self.selected_date.strftime("%A, %b %d %Y"))
        day_occs = expand_events_in_range(raw_events, self.selected_date, self.selected_date)
        self._fill_event_list(self.month_listbox, day_occs, show_date=False)
        self.month_empty_lbl.set_visible(not day_occs)

    def _fill_event_list(
        self,
        listbox: Gtk.ListBox,
        occurrences: List[Dict[str, Any]],
        show_date: bool = True,
    ) -> None:
        while True:
            c = listbox.get_first_child()
            if c is None:
                break
            listbox.remove(c)

        for occ in occurrences:
            row = Gtk.ListBoxRow()
            row._event_occ = occ  # type: ignore[attr-defined]

            outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            outer.add_css_class("event-row")

            bar = Gtk.Box()
            bar.add_css_class("cal-color-bar")
            outer.append(bar)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            col.set_hexpand(True)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            title = Gtk.Label(label=occ.get("summary") or "(No title)")
            title.set_halign(Gtk.Align.START)
            title.set_hexpand(True)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.add_css_class("event-title")
            top.append(title)

            if occ.get("recurring"):
                rep = Gtk.Image.new_from_icon_name("media-playlist-repeat-symbolic")
                rep.set_pixel_size(13)
                top.append(rep)
            col.append(top)

            s_dt: dt.datetime = occ["occ_start"]
            e_dt: dt.datetime = occ["occ_end"]
            if occ.get("all_day"):
                time_txt = f"{s_dt.strftime('%a %b %d')} · All day" if show_date else "All day"
            else:
                span = f"{s_dt.strftime('%H:%M')} – {e_dt.strftime('%H:%M')}"
                time_txt = f"{s_dt.strftime('%a %b %d')} · {span}" if show_date else span

            cal_name = occ.get("calendar_name") or ""
            if cal_name:
                time_txt += f" · {cal_name}"

            time_lbl = Gtk.Label(label=time_txt)
            time_lbl.set_halign(Gtk.Align.START)
            time_lbl.add_css_class("event-time")
            col.append(time_lbl)

            loc = (occ.get("location") or "").strip()
            if loc:
                loc_lbl = Gtk.Label(label=f"📍 {loc}")
                loc_lbl.set_halign(Gtk.Align.START)
                loc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                loc_lbl.add_css_class("event-meta")
                col.append(loc_lbl)

            outer.append(col)
            row.set_child(outer)
            listbox.append(row)

    def _on_event_row_activated(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        occ = getattr(row, "_event_occ", None)
        if occ is not None:
            self._open_event_dialog(occ)

    # ── Sync Worker ─────────────────────────────────────────────────────

    def _trigger_sync(self) -> bool:
        if self._busy:
            return False
        if not (self.cfg.server_url and self.cfg.username and self.cfg.password):
            self._open_settings_dialog()
            return False

        self._busy = True
        self.sync_btn.set_visible(False)
        self.sync_spinner.set_visible(True)
        self.sync_spinner.start()

        cfg_copy = CalDAVConfig(
            server_url=self.cfg.server_url,
            username=self.cfg.username,
            password=self.cfg.password,
        )

        def worker() -> None:
            try:
                cals = CalDAVClient.sync_all(cfg_copy, self.db)
                GLib.idle_add(self._on_sync_done, len(cals), None)
            except Exception as exc:
                GLib.idle_add(self._on_sync_done, 0, str(exc))

        threading.Thread(target=worker, daemon=True).start()
        return False

    def _on_sync_done(self, cal_count: int, error: Optional[str]) -> bool:
        self._busy = False
        self.sync_spinner.stop()
        self.sync_spinner.set_visible(False)
        self.sync_btn.set_visible(True)
        self._refresh_all_views()
        if error:
            self._show_toast(f"Sync failed: {error}")
        else:
            self._show_toast(f"Synced {cal_count} Nextcloud calendar(s)")
        return False

    # ── Event Editor Dialog ─────────────────────────────────────────────

    def _open_event_dialog(self, existing: Optional[Dict[str, Any]]) -> None:
        dialog = Adw.Dialog(title="Edit Event" if existing else "New Event")
        dialog.set_content_width(340)
        dialog.set_content_height(560)

        tview = Adw.ToolbarView()
        hdr = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dialog.close())
        hdr.pack_start(cancel_btn)

        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        hdr.pack_end(save_btn)
        tview.add_top_bar(hdr)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(10)
        box.set_margin_bottom(16)
        box.set_margin_start(10)
        box.set_margin_end(10)

        calendars = self.db.get_calendars(only_enabled=False)
        if not calendars:
            self.db.ensure_local_calendar()
            calendars = self.db.get_calendars(only_enabled=False)

        # Prefer Nextcloud calendar first when available
        calendars.sort(key=lambda c: (c["href"] == LOCAL_CALENDAR_HREF, c["displayname"].lower()))

        grp_main = Adw.PreferencesGroup()
        ent_title = Adw.EntryRow(title="Title")
        ent_loc = Adw.EntryRow(title="Location")
        ent_desc = Adw.EntryRow(title="Description")

        cal_row = Adw.ComboRow(title="Calendar")
        cal_row.set_model(Gtk.StringList.new([c["displayname"] for c in calendars]))
        grp_main.add(ent_title)
        grp_main.add(cal_row)
        grp_main.add(ent_loc)
        grp_main.add(ent_desc)
        box.append(grp_main)

        grp_time = Adw.PreferencesGroup(title="When")
        sw_all_day = Adw.SwitchRow(title="All-day event")
        ent_date = Adw.EntryRow(title="Date (YYYY-MM-DD)")
        ent_start = Adw.EntryRow(title="Start Time (HH:MM)")
        ent_end = Adw.EntryRow(title="End Time (HH:MM)")

        repeat_row = Adw.ComboRow(title="Repeat")
        repeat_row.set_model(Gtk.StringList.new(REPEAT_LABELS))

        grp_time.add(sw_all_day)
        grp_time.add(ent_date)
        grp_time.add(ent_start)
        grp_time.add(ent_end)
        grp_time.add(repeat_row)
        box.append(grp_time)

        def on_all_day_toggled(sw: Adw.SwitchRow, _pspec: object) -> None:
            timed = not sw.get_active()
            ent_start.set_visible(timed)
            ent_end.set_visible(timed)

        sw_all_day.connect("notify::active", on_all_day_toggled)

        if existing:
            ent_title.set_text(existing.get("summary") or "")
            ent_loc.set_text(existing.get("location") or "")
            ent_desc.set_text(existing.get("description") or "")
            s_dt = dt.datetime.fromisoformat(existing["dtstart_iso"])
            e_dt = dt.datetime.fromisoformat(existing["dtend_iso"])
            ent_date.set_text(s_dt.strftime("%Y-%m-%d"))
            ent_start.set_text(s_dt.strftime("%H:%M"))
            ent_end.set_text(e_dt.strftime("%H:%M"))
            sw_all_day.set_active(bool(existing.get("all_day")))

            cal_href = existing.get("calendar_href") or ""
            for idx, c in enumerate(calendars):
                if c["href"] == cal_href:
                    cal_row.set_selected(idx)
                    break
            cal_row.set_sensitive(False)

            rrule = (existing.get("rrule") or "").upper()
            for idx, prefix in enumerate(REPEAT_RULES):
                if prefix and prefix in rrule:
                    repeat_row.set_selected(idx)
                    break
        else:
            ent_date.set_text(self.selected_date.strftime("%Y-%m-%d"))
            now = dt.datetime.now().replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
            ent_start.set_text(now.strftime("%H:%M"))
            ent_end.set_text((now + dt.timedelta(hours=1)).strftime("%H:%M"))
            sw_all_day.set_active(False)

        on_all_day_toggled(sw_all_day, None)

        if existing:
            del_btn = Gtk.Button(label="Delete Event")
            del_btn.add_css_class("destructive-action")
            del_btn.connect("clicked", lambda *_: self._delete_event_from_dialog(dialog, existing))
            box.append(del_btn)

        scroll.set_child(box)
        tview.set_content(scroll)
        dialog.set_child(tview)

        def on_save(_btn: Gtk.Button) -> None:
            summary = ent_title.get_text().strip()
            if not summary:
                self._show_toast("Please enter an event title.")
                return
            try:
                day = dt.date.fromisoformat(ent_date.get_text().strip())
                all_day = sw_all_day.get_active()
                if all_day:
                    s_dt = dt.datetime.combine(day, dt.time(0, 0))
                    e_dt = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0, 0))
                else:
                    sh, sm = [int(x) for x in ent_start.get_text().strip().split(":")]
                    eh, em = [int(x) for x in ent_end.get_text().strip().split(":")]
                    s_dt = dt.datetime.combine(day, dt.time(sh, sm))
                    e_dt = dt.datetime.combine(day, dt.time(eh, em))
                    if e_dt <= s_dt:
                        e_dt = s_dt + dt.timedelta(minutes=30)
            except ValueError:
                self._show_toast("Invalid date or time format (use YYYY-MM-DD and HH:MM).")
                return

            sel_cal = calendars[cal_row.get_selected()]
            cal_href = sel_cal["href"]
            uid = existing["uid"] if existing else f"pinecal-{uuid.uuid4().hex}@pinephone"
            ex_href = existing.get("href", "") if existing else ""
            rep_idx = repeat_row.get_selected()
            rrule_str = REPEAT_RULES[rep_idx] if rep_idx < len(REPEAT_RULES) else ""

            ics_text = build_vevent_ics(
                uid=uid,
                summary=summary,
                start_dt=s_dt,
                end_dt=e_dt,
                all_day=all_day,
                location=ent_loc.get_text().strip(),
                description=ent_desc.get_text().strip(),
                rrule_str=rrule_str,
            )

            ev_record = {
                "uid": uid,
                "href": ex_href,
                "etag": "",
                "summary": summary,
                "location": ent_loc.get_text().strip(),
                "description": ent_desc.get_text().strip(),
                "dtstart_iso": s_dt.isoformat(),
                "dtend_iso": e_dt.isoformat(),
                "all_day": all_day,
                "rrule": rrule_str,
                "exdates": "",
                "raw_ics": ics_text,
            }

            if cal_href == LOCAL_CALENDAR_HREF:
                self.db.upsert_events(cal_href, [ev_record])
                dialog.close()
                self._refresh_all_views()
                self._show_toast("Saved local event")
                return

            save_btn.set_sensitive(False)
            cfg_copy = CalDAVConfig(
                server_url=self.cfg.server_url,
                username=self.cfg.username,
                password=self.cfg.password,
            )

            def worker() -> None:
                try:
                    new_href, etag = CalDAVClient.put_event(
                        cfg_copy, cal_href, uid, ics_text, existing_href=ex_href
                    )
                    ev_record["href"] = new_href
                    ev_record["etag"] = etag
                    self.db.upsert_events(cal_href, [ev_record])
                    GLib.idle_add(self._on_dialog_saved, dialog, None)
                except Exception as exc:
                    GLib.idle_add(self._on_dialog_saved, dialog, str(exc), save_btn)

            threading.Thread(target=worker, daemon=True).start()

        save_btn.connect("clicked", on_save)
        dialog.present(self)

    def _on_dialog_saved(
        self,
        dialog: Adw.Dialog,
        error: Optional[str],
        btn: Optional[Gtk.Button] = None,
    ) -> bool:
        if btn is not None:
            btn.set_sensitive(True)
        if error:
            self._show_toast(error)
            return False
        dialog.close()
        self._refresh_all_views()
        self._show_toast("Saved to Nextcloud")
        return False

    def _delete_event_from_dialog(self, dialog: Adw.Dialog, ev: Dict[str, Any]) -> None:
        cal_href = ev["calendar_href"]
        uid = ev["uid"]
        ev_href = ev.get("href", "")

        if cal_href == LOCAL_CALENDAR_HREF or not ev_href:
            self.db.delete_event(cal_href, uid)
            dialog.close()
            self._refresh_all_views()
            self._show_toast("Event deleted")
            return

        cfg_copy = CalDAVConfig(
            server_url=self.cfg.server_url,
            username=self.cfg.username,
            password=self.cfg.password,
        )

        def worker() -> None:
            try:
                CalDAVClient.delete_event(cfg_copy, ev_href)
                self.db.delete_event(cal_href, uid)
                GLib.idle_add(self._on_dialog_saved, dialog, None)
            except Exception as exc:
                GLib.idle_add(self._on_dialog_saved, dialog, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    # ── Settings & Calendar Toggles Dialog ──────────────────────────────

    def _open_settings_dialog(self) -> None:
        dialog = Adw.Dialog(title="Nextcloud CalDAV")
        dialog.set_content_width(340)
        dialog.set_content_height(540)

        tview = Adw.ToolbarView()
        hdr = Adw.HeaderBar()
        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda *_: dialog.close())
        hdr.pack_start(close_btn)
        tview.add_top_bar(hdr)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(10)
        box.set_margin_bottom(16)
        box.set_margin_start(10)
        box.set_margin_end(10)

        grp_conn = Adw.PreferencesGroup(
            title="Nextcloud Account",
            description="Uses /.well-known/caldav -> /remote.php/dav/",
        )
        ent_url = Adw.EntryRow(title="Server URL")
        ent_url.set_text(self.cfg.server_url)
        ent_user = Adw.EntryRow(title="Username")
        ent_user.set_text(self.cfg.username)
        ent_pass = Adw.PasswordEntryRow(title="Password / App Password")
        ent_pass.set_text(self.cfg.password)

        grp_conn.add(ent_url)
        grp_conn.add(ent_user)
        grp_conn.add(ent_pass)
        box.append(grp_conn)

        btn_sync = Gtk.Button(label="Connect & Sync Calendars")
        btn_sync.add_css_class("suggested-action")
        btn_sync.add_css_class("pill")
        box.append(btn_sync)

        cals = self.db.get_calendars(only_enabled=False)
        if cals:
            grp_cals = Adw.PreferencesGroup(title="Visible Calendars")
            for c in cals:
                sw = Adw.SwitchRow(title=c["displayname"], subtitle=c["href"])
                sw.set_active(bool(c.get("enabled", 1)))
                sw.connect(
                    "notify::active",
                    lambda row, _p, href=c["href"]: self._on_cal_toggled(href, row.get_active()),
                )
                grp_cals.add(sw)
            box.append(grp_cals)

        scroll.set_child(box)
        tview.set_content(scroll)
        dialog.set_child(tview)

        def on_connect(_btn: Gtk.Button) -> None:
            try:
                norm_url = normalize_server_url(ent_url.get_text())
            except ValueError as exc:
                self._show_toast(str(exc))
                return
            user = ent_user.get_text().strip()
            pwd = ent_pass.get_text()
            if not norm_url or not user or not pwd:
                self._show_toast("Fill in Server URL, Username, and Password.")
                return
            self.cfg.server_url = norm_url
            self.cfg.username = user
            self.cfg.password = pwd
            save_config(self.cfg)
            dialog.close()
            self._refresh_all_views()
            self._trigger_sync()

        btn_sync.connect("clicked", on_connect)
        dialog.present(self)

    def _on_cal_toggled(self, href: str, active: bool) -> None:
        self.db.set_calendar_enabled(href, active)
        self._refresh_all_views()

    def _show_toast(self, message: str) -> bool:
        self.toast_overlay.add_toast(Adw.Toast(title=message))
        return False


class PineCalApplication(Adw.Application):
    """Libadwaita application wrapper for PineCal."""

    def __init__(self, flags: Gio.ApplicationFlags = Gio.ApplicationFlags.FLAGS_NONE) -> None:
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: Optional[PineCalWindow] = None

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
            self.window = PineCalWindow(self)
        self.window.present()

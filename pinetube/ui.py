"""Responsive GTK4 + Libadwaita mobile UI for PineTube."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID, APP_NAME
from .db import PineTubeDB, fetch_thumbnail_async
from .player import PineTubePlayer
from .youtube import (
    StreamInfo,
    VideoItem,
    extract_video_id,
    fetch_subscription_feed,
    format_duration,
    format_published_date,
    format_views,
    resolve_stream,
    search_videos,
)


TOPICS = ("Linux Mobile", "Tech", "Science", "Music", "News", "Documentaries")
QUALITY_CHOICES = (360, 480, 720, 1080)
SPEED_CHOICES = (0.75, 1.0, 1.25, 1.5, 2.0)


class PineTubeWindow(Adw.ApplicationWindow):
    """Lightweight mobile-first YouTube browser and hardware-accelerated player."""

    def __init__(self, app: Adw.Application, db: Optional[PineTubeDB] = None, initial_url: Optional[str] = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self._cleaned_up = False
        self.db = db if db is not None else PineTubeDB()

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pinetube-window")

        try:
            self._max_height = int(self.db.get_pref("max_height", "720"))
        except ValueError:
            self._max_height = 720
        if self._max_height not in QUALITY_CHOICES:
            self._max_height = 720

        try:
            self._speed = float(self.db.get_pref("speed", "1.0"))
        except ValueError:
            self._speed = 1.0
        if self._speed not in SPEED_CHOICES:
            self._speed = 1.0

        self._audio_only = self.db.get_pref("audio_only", "0") == "1"
        self._active_topic = TOPICS[0]
        self._topic_buttons: dict[str, Gtk.Button] = {}

        self._current_item: Optional[VideoItem] = None
        self._current_stream: Optional[StreamInfo] = None
        self._resolve_token = 0
        self._seeking = False
        self._seek_debounce_id: Optional[int] = None
        self._seek_guard_id: Optional[int] = None
        self._hud_visible = True
        self._hud_hide_timer_id: Optional[int] = None
        self._pos_timer_id: Optional[int] = None
        self._history_save_tick = 0
        self._is_fullscreen = False
        self._inhibit_cookie = 0
        self._ss_cookie = 0
        self._cleaned_up = False
        self._active_paintable: Optional[object] = None

        self.player = PineTubePlayer(
            on_paintable=self._on_player_paintable,
            on_state_changed=self._on_player_state_changed,
            on_buffering=self._on_player_buffering,
            on_eos=self._on_player_eos,
            on_error=self._on_player_error,
        )

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::fullscreened", self._on_fullscreen_changed)

        self._pos_timer_id = GLib.timeout_add(500, self._poll_player_position)

        self._refresh_library()
        self._refresh_subscriptions(fetch_feed=bool(self.db.list_subscriptions()))

        if initial_url:
            vid = extract_video_id(initial_url)
            if vid:
                self.play_video(VideoItem(video_id=vid, title="Loading video…"))
            else:
                self.search_entry.set_text(initial_url)
                self._run_search(initial_url)
        else:
            self._run_search(self._active_topic)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.root_stack = Gtk.Stack()
        self.root_stack.set_hhomogeneous(False)
        self.root_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.toast_overlay.set_child(self.root_stack)

        self._build_browse_view()
        self._build_player_view()
        self.root_stack.set_visible_child_name("browse")

    def _build_browse_view(self) -> None:
        tv = Adw.ToolbarView()

        self.browse_stack = Adw.ViewStack()
        header = Adw.HeaderBar()
        self.switcher_title = Adw.WindowTitle(title=APP_NAME, subtitle="")
        header.set_title_widget(self.switcher_title)

        refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Refresh Current Tab",
        )
        refresh_btn.connect("clicked", lambda *_: self._on_refresh_browse())
        header.pack_end(refresh_btn)
        tv.add_top_bar(header)

        tv.set_content(self.browse_stack)

        # Bottom container: optional Mini-Player + ViewSwitcherBar
        bottom_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.mini_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mini_bar.add_css_class("mini-player-bar")
        self.mini_bar.set_visible(False)

        mini_info_btn = Gtk.Button()
        mini_info_btn.add_css_class("flat")
        mini_info_btn.set_hexpand(True)
        mini_info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.mini_title = Gtk.Label(
            label="",
            xalign=0,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=22,
        )
        self.mini_title.add_css_class("heading")
        self.mini_sub = Gtk.Label(
            label="",
            xalign=0,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=22,
        )
        self.mini_sub.add_css_class("dim-label")
        mini_info_box.append(self.mini_title)
        mini_info_box.append(self.mini_sub)
        mini_info_btn.set_child(mini_info_box)
        mini_info_btn.connect("clicked", lambda *_: self.root_stack.set_visible_child_name("player"))

        self.mini_play_btn = Gtk.Button(icon_name="media-playback-pause-symbolic")
        self.mini_play_btn.add_css_class("flat")
        self.mini_play_btn.connect("clicked", lambda *_: self.player.toggle_play_pause())

        mini_close_btn = Gtk.Button(icon_name="window-close-symbolic")
        mini_close_btn.add_css_class("flat")
        mini_close_btn.connect("clicked", lambda *_: self._stop_and_clear_mini())

        self.mini_bar.append(mini_info_btn)
        self.mini_bar.append(self.mini_play_btn)
        self.mini_bar.append(mini_close_btn)
        bottom_box.append(self.mini_bar)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.browse_stack)
        self.switcher_bar.set_reveal(True)
        bottom_box.append(self.switcher_bar)
        tv.add_bottom_bar(bottom_box)

        # Tab 1: Explore / Search
        explore_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_start=8, margin_end=8, margin_bottom=8)

        self.search_entry = Gtk.SearchEntry(placeholder_text="Search YouTube or paste URL…")
        self.search_entry.connect("activate", self._on_search_submitted)
        explore_box.append(self.search_entry)

        topic_scroll = Gtk.ScrolledWindow()
        topic_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        topic_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for topic in TOPICS:
            btn = Gtk.Button(label=topic)
            btn.add_css_class("topic-pill")
            if topic == self._active_topic:
                btn.add_css_class("topic-pill-active")
            btn.connect("clicked", self._on_topic_clicked, topic)
            self._topic_buttons[topic] = btn
            topic_box.append(btn)
        topic_scroll.set_child(topic_box)
        explore_box.append(topic_scroll)

        self.explore_spinner = Gtk.Spinner(halign=Gtk.Align.CENTER)
        self.explore_spinner.set_visible(False)
        explore_box.append(self.explore_spinner)

        self.explore_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        explore_scroll = Gtk.ScrolledWindow(vexpand=True)
        explore_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        explore_scroll.set_child(self.explore_list_box)
        explore_box.append(explore_scroll)

        self.browse_stack.add_titled_with_icon(explore_box, "explore", "Explore", "system-search-symbolic")

        # Tab 2: Subscriptions
        subs_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_start=8, margin_end=8, margin_bottom=8)
        self.subs_channels_scroll = Gtk.ScrolledWindow()
        self.subs_channels_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.subs_channels_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.subs_channels_scroll.set_child(self.subs_channels_box)
        subs_outer.append(self.subs_channels_scroll)

        self.subs_spinner = Gtk.Spinner(halign=Gtk.Align.CENTER)
        self.subs_spinner.set_visible(False)
        subs_outer.append(self.subs_spinner)

        self.subs_feed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        subs_scroll = Gtk.ScrolledWindow(vexpand=True)
        subs_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        subs_scroll.set_child(self.subs_feed_box)
        subs_outer.append(subs_scroll)

        self.browse_stack.add_titled_with_icon(subs_outer, "subscriptions", "Subscriptions", "emblem-favorite-symbolic")

        # Tab 3: Library (Watch Later + History)
        lib_scroll = Gtk.ScrolledWindow(vexpand=True)
        lib_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        lib_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=8, margin_start=8, margin_end=8, margin_bottom=12)

        wl_hdr = Gtk.Label(label="Watch Later", xalign=0)
        wl_hdr.add_css_class("title-4")
        lib_box.append(wl_hdr)
        self.bookmarks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        lib_box.append(self.bookmarks_box)

        hist_hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hist_hdr = Gtk.Label(label="Watch History", xalign=0, hexpand=True)
        hist_hdr.add_css_class("title-4")
        clear_hist_btn = Gtk.Button(label="Clear")
        clear_hist_btn.add_css_class("flat")
        clear_hist_btn.connect("clicked", lambda *_: (self.db.clear_history(), self._refresh_library()))
        hist_hdr_row.append(hist_hdr)
        hist_hdr_row.append(clear_hist_btn)
        lib_box.append(hist_hdr_row)

        self.history_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        lib_box.append(self.history_box)

        lib_scroll.set_child(lib_box)
        self.browse_stack.add_titled_with_icon(lib_scroll, "library", "Library", "folder-videos-symbolic")

        self.root_stack.add_named(tv, "browse")

    def _build_player_view(self) -> None:
        self.player_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Video Stage
        self.stage_overlay = Gtk.Overlay()
        self.stage_overlay.add_css_class("player-stage")
        self.stage_overlay.set_size_request(-1, 220)
        self.stage_overlay.set_hexpand(True)

        self.video_picture = Gtk.Picture()
        self.video_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.video_picture.set_can_shrink(True)
        self.video_picture.set_hexpand(True)
        self.video_picture.set_vexpand(True)
        self.stage_overlay.set_child(self.video_picture)

        # Tap on stage toggles HUD controls
        tap = Gtk.GestureClick()
        tap.connect("released", lambda *_: self._toggle_hud())
        self.video_picture.add_controller(tap)

        # Audio-only overlay badge
        self.audio_only_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        self.audio_only_box.set_can_target(False)
        self.audio_only_box.set_visible(False)
        ao_icon = Gtk.Image.new_from_icon_name("audio-headphones-symbolic")
        ao_icon.set_pixel_size(48)
        ao_lbl = Gtk.Label(label="Audio-Only Playback")
        ao_lbl.add_css_class("title-4")
        self.audio_only_box.append(ao_icon)
        self.audio_only_box.append(ao_lbl)
        self.stage_overlay.add_overlay(self.audio_only_box)

        # Top HUD Bar
        self.hud_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.hud_top.add_css_class("player-hud-top")
        self.hud_top.set_valign(Gtk.Align.START)

        back_btn = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back to Browse")
        back_btn.add_css_class("hud-pill-btn")
        back_btn.connect("clicked", lambda *_: self._exit_player_to_browse())

        self.hud_title = Gtk.Label(
            label="",
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=22,
        )
        self.hud_title.add_css_class("heading")

        self.audio_btn = Gtk.Button(
            icon_name="audio-headphones-symbolic",
            tooltip_text="Audio-Only Playback",
        )
        self.audio_btn.add_css_class("hud-pill-btn")
        if self._audio_only:
            self.audio_btn.add_css_class("hud-pill-active")
        self.audio_btn.connect("clicked", lambda *_: self._on_toggle_audio_only())

        self.quality_btn = Gtk.Button(label=f"{self._max_height}p")
        self.quality_btn.add_css_class("hud-pill-btn")
        self.quality_btn.connect("clicked", lambda *_: self._on_cycle_quality())

        self.speed_btn = Gtk.Button(label=f"{self._speed:g}×")
        self.speed_btn.add_css_class("hud-pill-btn")
        self.speed_btn.connect("clicked", lambda *_: self._on_cycle_speed())

        self.fs_btn = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Fullscreen")
        self.fs_btn.add_css_class("hud-pill-btn")
        self.fs_btn.connect("clicked", lambda *_: self.unfullscreen() if self._is_fullscreen else self.fullscreen())

        for w in (back_btn, self.hud_title, self.audio_btn, self.quality_btn, self.speed_btn, self.fs_btn):
            self.hud_top.append(w)
        self.stage_overlay.add_overlay(self.hud_top)

        # Center HUD Transport (-10s, Play/Pause, +10s) + Spinner
        self.hud_center = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=18,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        back10_btn = Gtk.Button(icon_name="media-seek-backward-symbolic", tooltip_text="Back 10s")
        back10_btn.add_css_class("hud-skip-btn")
        back10_btn.connect("clicked", lambda *_: (self.player.seek_relative(-10.0), self._schedule_hud_autohide()))

        self.play_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Play / Pause")
        self.play_btn.add_css_class("hud-play-btn")
        self.play_btn.connect("clicked", lambda *_: (self.player.toggle_play_pause(), self._schedule_hud_autohide()))

        fwd10_btn = Gtk.Button(icon_name="media-seek-forward-symbolic", tooltip_text="Forward 10s")
        fwd10_btn.add_css_class("hud-skip-btn")
        fwd10_btn.connect("clicked", lambda *_: (self.player.seek_relative(10.0), self._schedule_hud_autohide()))

        self.player_spinner = Gtk.Spinner()
        self.player_spinner.set_visible(False)

        self.hud_center.append(back10_btn)
        self.hud_center.append(self.play_btn)
        self.hud_center.append(fwd10_btn)
        self.hud_center.append(self.player_spinner)
        self.stage_overlay.add_overlay(self.hud_center)

        # Bottom HUD Seekbar
        self.hud_bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.hud_bottom.add_css_class("player-hud-bottom")
        self.hud_bottom.set_valign(Gtk.Align.END)

        self.pos_label = Gtk.Label(label="0:00")
        self.pos_label.add_css_class("hud-time-label")

        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 1.0)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.set_hexpand(True)
        self.seek_scale.connect("change-value", self._on_seek_change_value)

        self.dur_label = Gtk.Label(label="0:00")
        self.dur_label.add_css_class("hud-time-label")

        self.hud_bottom.append(self.pos_label)
        self.hud_bottom.append(self.seek_scale)
        self.hud_bottom.append(self.dur_label)
        self.stage_overlay.add_overlay(self.hud_bottom)

        self.player_root.append(self.stage_overlay)

        # Metadata / Actions below video
        self.meta_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.meta_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        meta_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_start=8, margin_end=8, margin_bottom=14)

        self.meta_title = Gtk.Label(
            label="",
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            width_chars=1,
            max_width_chars=28,
        )
        self.meta_title.add_css_class("title-3")
        meta_box.append(self.meta_title)

        chan_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.meta_channel = Gtk.Label(
            label="",
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=22,
        )
        self.meta_channel.add_css_class("dim-label")
        self.sub_btn = Gtk.Button(label="Subscribe")
        self.sub_btn.add_css_class("pill")
        self.sub_btn.add_css_class("action-pill")
        self.sub_btn.connect("clicked", lambda *_: self._on_toggle_subscribe())
        chan_row.append(self.meta_channel)
        chan_row.append(self.sub_btn)
        meta_box.append(chan_row)

        actions_row = Gtk.FlowBox()
        actions_row.set_selection_mode(Gtk.SelectionMode.NONE)
        actions_row.set_homogeneous(False)
        actions_row.set_column_spacing(6)
        actions_row.set_row_spacing(6)
        actions_row.set_min_children_per_line(1)
        actions_row.set_max_children_per_line(3)

        self.save_btn = Gtk.Button(label="Watch Later")
        self.save_btn.add_css_class("pill")
        self.save_btn.add_css_class("action-pill")
        self.save_btn.connect("clicked", lambda *_: self._on_toggle_bookmark())

        copy_btn = Gtk.Button(label="Copy Link")
        copy_btn.add_css_class("pill")
        copy_btn.add_css_class("action-pill")
        copy_btn.connect("clicked", lambda *_: self._on_copy_video_link())

        self.codec_badge = Gtk.Label(
            label="",
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=20,
        )
        self.codec_badge.add_css_class("codec-badge")
        self.codec_badge.set_halign(Gtk.Align.START)
        self.codec_badge.set_valign(Gtk.Align.CENTER)

        actions_row.append(self.save_btn)
        actions_row.append(copy_btn)
        actions_row.append(self.codec_badge)
        meta_box.append(actions_row)

        self.desc_label = Gtk.Label(
            label="",
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            width_chars=1,
            max_width_chars=32,
            selectable=True,
        )
        self.desc_label.add_css_class("body")
        self.desc_expander = Gtk.Expander(label="Description", child=self.desc_label)
        meta_box.append(self.desc_expander)

        self.meta_scroll.set_child(meta_box)
        self.player_root.append(self.meta_scroll)

        self.root_stack.add_named(self.player_root, "player")

    # ------------------------------------------------------------------
    # Card Builders & Browse Population
    # ------------------------------------------------------------------
    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _build_video_card(self, item: VideoItem, resume_pos: float = 0.0) -> Gtk.Widget:
        btn = Gtk.Button()
        btn.add_css_class("video-card")
        btn.connect("clicked", lambda *_: self.play_video(item))

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        thumb_ov = Gtk.Overlay()
        thumb_ov.add_css_class("thumb-box")
        thumb_ov.set_overflow(Gtk.Overflow.HIDDEN)
        thumb_ov.set_size_request(116, 66)
        pic = Gtk.Picture()
        pic.set_size_request(116, 66)
        pic.set_content_fit(Gtk.ContentFit.COVER)
        pic.set_can_shrink(True)
        thumb_ov.set_child(pic)

        dur_str = format_duration(item.duration)
        if dur_str:
            badge = Gtk.Label(label=dur_str)
            badge.add_css_class("duration-badge")
            badge.set_halign(Gtk.Align.END)
            badge.set_valign(Gtk.Align.END)
            thumb_ov.add_overlay(badge)

        row.append(thumb_ov)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        title_lbl = Gtk.Label(
            label=item.title,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=24,
        )
        title_lbl.add_css_class("heading")
        info_box.append(title_lbl)

        parts = [
            p
            for p in (
                item.channel,
                format_published_date(item.published),
                format_views(item.view_count),
            )
            if p
        ]
        if resume_pos >= 3.0:
            parts.append(f"Resume {format_duration(resume_pos)}")
        sub_lbl = Gtk.Label(
            label=" · ".join(parts),
            xalign=0,
            ellipsize=Pango.EllipsizeMode.END,
            width_chars=1,
            max_width_chars=24,
        )
        sub_lbl.add_css_class("dim-label")
        info_box.append(sub_lbl)

        row.append(info_box)
        btn.set_child(row)

        if item.thumbnail_url:
            def _on_thumb(path: Optional[str]) -> None:
                if path and not self._cleaned_up:
                    GLib.idle_add(lambda p=path: (pic.set_filename(p), False)[1])

            fetch_thumbnail_async(item.thumbnail_url, _on_thumb)

        return btn

    def _on_topic_clicked(self, _btn: Gtk.Button, topic: str) -> None:
        self._active_topic = topic
        for name, b in self._topic_buttons.items():
            if name == topic:
                b.add_css_class("topic-pill-active")
            else:
                b.remove_css_class("topic-pill-active")
        self._run_search(topic)

    def _on_search_submitted(self, entry: Gtk.SearchEntry) -> None:
        text = entry.get_text().strip()
        if not text:
            return
        vid = extract_video_id(text)
        if vid:
            self.play_video(VideoItem(video_id=vid, title="Loading video…"))
        else:
            self._run_search(text)

    def _on_refresh_browse(self) -> None:
        tab = self.browse_stack.get_visible_child_name()
        if tab == "explore":
            q = self.search_entry.get_text().strip() or self._active_topic
            self._run_search(q)
        elif tab == "subscriptions":
            self._refresh_subscriptions(fetch_feed=True)
        else:
            self._refresh_library()

    def _run_search(self, query: str) -> None:
        self.explore_spinner.set_visible(True)
        self.explore_spinner.start()

        def work() -> None:
            try:
                items = search_videos(query, limit=16)
                err = None
            except Exception as exc:
                items = []
                err = str(exc)
            GLib.idle_add(self._apply_search_results, items, err)

        threading.Thread(target=work, daemon=True).start()

    def _apply_search_results(self, items: List[VideoItem], err: Optional[str]) -> bool:
        self.explore_spinner.stop()
        self.explore_spinner.set_visible(False)
        self._clear_box(self.explore_list_box)
        if err:
            self.toast_overlay.add_toast(Adw.Toast(title=f"Search error: {err}"))
        if not items:
            empty = Gtk.Label(label="No videos found. Try another search.", margin_top=24)
            empty.add_css_class("dim-label")
            self.explore_list_box.append(empty)
            return False
        for item in items:
            self.explore_list_box.append(self._build_video_card(item))
        return False

    def _refresh_subscriptions(self, fetch_feed: bool = True) -> None:
        subs = self.db.list_subscriptions()
        self._clear_box(self.subs_channels_box)
        for sub in subs:
            btn = Gtk.Button(label=sub["channel_name"])
            btn.add_css_class("topic-pill")
            btn.connect("clicked", lambda _b, s=sub: self._run_search_from_subs(s["channel_name"]))
            self.subs_channels_box.append(btn)

        if not subs:
            self._clear_box(self.subs_feed_box)
            empty = Gtk.Label(
                label="No subscriptions yet.\nOpen any video and tap Subscribe.",
                justify=Gtk.Justification.CENTER,
                margin_top=24,
            )
            empty.add_css_class("dim-label")
            self.subs_feed_box.append(empty)
            return

        if not fetch_feed:
            return

        self.subs_spinner.set_visible(True)
        self.subs_spinner.start()

        def work() -> None:
            items = fetch_subscription_feed(subs, max_per_channel=6)
            GLib.idle_add(self._apply_subs_feed, items)

        threading.Thread(target=work, daemon=True).start()

    def _run_search_from_subs(self, channel_name: str) -> None:
        self.search_entry.set_text(channel_name)
        self.browse_stack.set_visible_child_name("explore")
        self._run_search(channel_name)

    def _apply_subs_feed(self, items: List[VideoItem]) -> bool:
        self.subs_spinner.stop()
        self.subs_spinner.set_visible(False)
        self._clear_box(self.subs_feed_box)
        if not items:
            lbl = Gtk.Label(label="No recent uploads fetched.", margin_top=24)
            lbl.add_css_class("dim-label")
            self.subs_feed_box.append(lbl)
            return False
        for item in items:
            self.subs_feed_box.append(self._build_video_card(item))
        return False

    def _refresh_library(self) -> None:
        self._clear_box(self.bookmarks_box)
        bookmarks = self.db.list_bookmarks()
        if not bookmarks:
            lbl = Gtk.Label(label="No saved videos yet.", xalign=0)
            lbl.add_css_class("dim-label")
            self.bookmarks_box.append(lbl)
        else:
            for b in bookmarks:
                item = VideoItem(
                    video_id=b["video_id"],
                    title=b["title"],
                    channel=b["channel"],
                    channel_id=b["channel_id"],
                    duration=b["duration"],
                    thumbnail_url=b["thumb_url"],
                    published=b.get("published", ""),
                )
                self.bookmarks_box.append(self._build_video_card(item))

        self._clear_box(self.history_box)
        hist = self.db.list_history(limit=25)
        if not hist:
            lbl = Gtk.Label(label="Your watch history is empty.", xalign=0)
            lbl.add_css_class("dim-label")
            self.history_box.append(lbl)
        else:
            for h in hist:
                item = VideoItem(
                    video_id=h["video_id"],
                    title=h["title"],
                    channel=h["channel"],
                    channel_id=h["channel_id"],
                    duration=h["duration"],
                    thumbnail_url=h["thumb_url"],
                    published=h.get("published", ""),
                )
                self.history_box.append(self._build_video_card(item, resume_pos=float(h["position"] or 0.0)))

    # ------------------------------------------------------------------
    # Stream Resolution & Playback Control
    # ------------------------------------------------------------------
    def play_video(self, item: VideoItem) -> None:
        self._save_current_progress()
        self._current_item = item
        self.root_stack.set_visible_child_name("player")
        self._set_hud_visible(True)

        self.hud_title.set_text(item.title)
        self.meta_title.set_text(item.title)
        chan_text = " · ".join(
            p for p in (item.channel, format_published_date(item.published)) if p
        )
        self.meta_channel.set_text(chan_text or "Loading…")
        self.desc_label.set_text("")
        self.codec_badge.set_text("Resolving…")
        self.audio_only_box.set_visible(self._audio_only)

        self._update_sub_bookmark_buttons(item.video_id, item.channel_id)

        self.player_spinner.set_visible(True)
        self.player_spinner.start()

        self._resolve_token += 1
        token = self._resolve_token
        resume_pos = self.db.get_resume_position(item.video_id)

        def work() -> None:
            try:
                stream = resolve_stream(
                    item.video_id,
                    max_height=self._max_height,
                    audio_only=self._audio_only,
                )
                err = None
            except Exception as exc:
                stream = None
                err = str(exc)
            GLib.idle_add(self._on_stream_resolved, token, stream, err, resume_pos)

        threading.Thread(target=work, daemon=True).start()

    def _on_stream_resolved(
        self,
        token: int,
        stream: Optional[StreamInfo],
        err: Optional[str],
        resume_pos: float,
    ) -> bool:
        if token != self._resolve_token or self._cleaned_up:
            return False
        if err or stream is None:
            self.player_spinner.stop()
            self.player_spinner.set_visible(False)
            self.codec_badge.set_text("Error")
            self.toast_overlay.add_toast(Adw.Toast(title=f"Playback failed: {err or 'unavailable'}"))
            return False

        self._current_stream = stream
        prev_pub = self._current_item.published if self._current_item else ""
        published = stream.published or format_published_date(prev_pub)
        self._current_item = VideoItem(
            video_id=stream.video_id,
            title=stream.title,
            channel=stream.channel,
            channel_id=stream.channel_id,
            channel_url=stream.channel_url,
            duration=stream.duration,
            thumbnail_url=stream.thumbnail_url,
            published=published,
            description=stream.description,
        )

        self.hud_title.set_text(stream.title)
        self.meta_title.set_text(stream.title)
        self.meta_channel.set_text(" · ".join(p for p in (stream.channel, published) if p))
        self.desc_label.set_text(stream.description[:3000] if stream.description else "No description.")
        self.codec_badge.set_text(f"{stream.resolution_label} · {stream.codec_label}".strip(" ·"))
        self.audio_only_box.set_visible(stream.is_audio_only)
        self.mini_title.set_text(stream.title)
        self.mini_sub.set_text(f"{stream.channel} · {stream.resolution_label}")
        self._update_sub_bookmark_buttons(stream.video_id, stream.channel_id)

        self.db.upsert_history(
            video_id=stream.video_id,
            title=stream.title,
            channel=stream.channel,
            channel_id=stream.channel_id,
            duration=stream.duration,
            thumb_url=stream.thumbnail_url,
            position=resume_pos,
            published=published,
        )

        try:
            self.player.load_stream(stream, start_pos=resume_pos, auto_play=True)
            if self._speed != 1.0:
                GLib.timeout_add(900, lambda: (self.player.set_rate(self._speed), False)[1])
        except Exception as exc:
            self.player_spinner.stop()
            self.player_spinner.set_visible(False)
            self.toast_overlay.add_toast(Adw.Toast(title=f"Player error: {exc}"))
        return False

    def _update_sub_bookmark_buttons(self, video_id: str, channel_id: str) -> None:
        subbed = self.db.is_subscribed(channel_id)
        self.sub_btn.set_label("Subscribed" if subbed else "Subscribe")
        self.sub_btn.set_sensitive(bool(channel_id))

        saved = self.db.is_bookmarked(video_id)
        self.save_btn.set_label("Saved" if saved else "Watch Later")

    def _on_toggle_subscribe(self) -> None:
        item = self._current_item
        if not item or not item.channel_id:
            return
        if self.db.is_subscribed(item.channel_id):
            self.db.remove_subscription(item.channel_id)
            self.toast_overlay.add_toast(Adw.Toast(title=f"Unsubscribed from {item.channel}"))
        else:
            self.db.add_subscription(item.channel_id, item.channel, item.channel_url)
            self.toast_overlay.add_toast(Adw.Toast(title=f"Subscribed to {item.channel}"))
        self._update_sub_bookmark_buttons(item.video_id, item.channel_id)
        self._refresh_subscriptions(fetch_feed=True)

    def _on_toggle_bookmark(self) -> None:
        item = self._current_item
        if not item or not item.video_id:
            return
        if self.db.is_bookmarked(item.video_id):
            self.db.remove_bookmark(item.video_id)
            self.toast_overlay.add_toast(Adw.Toast(title="Removed from Watch Later"))
        else:
            self.db.add_bookmark(
                item.video_id,
                item.title,
                item.channel,
                item.channel_id,
                item.duration,
                item.thumbnail_url,
                published=item.published,
            )
            self.toast_overlay.add_toast(Adw.Toast(title="Saved to Watch Later"))
        self._update_sub_bookmark_buttons(item.video_id, item.channel_id)
        self._refresh_library()

    def _on_copy_video_link(self) -> None:
        if not self._current_item:
            return
        url = f"https://www.youtube.com/watch?v={self._current_item.video_id}"
        Gdk.Display.get_default().get_clipboard().set(url)
        self.toast_overlay.add_toast(Adw.Toast(title="Copied YouTube link"))

    def _on_toggle_audio_only(self) -> None:
        self._audio_only = not self._audio_only
        self.db.set_pref("audio_only", "1" if self._audio_only else "0")
        if self._audio_only:
            self.audio_btn.add_css_class("hud-pill-active")
        else:
            self.audio_btn.remove_css_class("hud-pill-active")
        if self._current_item:
            self._save_current_progress()
            self.play_video(self._current_item)

    def _on_cycle_quality(self) -> None:
        idx = (QUALITY_CHOICES.index(self._max_height) + 1) % len(QUALITY_CHOICES)
        self._max_height = QUALITY_CHOICES[idx]
        self.db.set_pref("max_height", str(self._max_height))
        self.quality_btn.set_label(f"{self._max_height}p")
        if self._current_item and not self._audio_only:
            self._save_current_progress()
            self.play_video(self._current_item)

    def _on_cycle_speed(self) -> None:
        idx = (SPEED_CHOICES.index(self._speed) + 1) % len(SPEED_CHOICES)
        self._speed = SPEED_CHOICES[idx]
        self.db.set_pref("speed", str(self._speed))
        self.speed_btn.set_label(f"{self._speed:g}×")
        self.player.set_rate(self._speed)

    def _on_seek_change_value(
        self,
        _scale: Gtk.Scale,
        scroll: Gtk.ScrollType,
        value: float,
    ) -> bool:
        self._seeking = True
        upper = self.seek_scale.get_adjustment().get_upper()
        target = max(0.0, min(value, upper) if upper > 0 else value)
        self.pos_label.set_text(format_duration(target) or "0:00")
        self._schedule_hud_autohide()

        if self._seek_debounce_id is not None:
            GLib.source_remove(self._seek_debounce_id)
            self._seek_debounce_id = None
        if self._seek_guard_id is not None:
            GLib.source_remove(self._seek_guard_id)
            self._seek_guard_id = None

        if scroll in (
            Gtk.ScrollType.STEP_BACKWARD,
            Gtk.ScrollType.STEP_FORWARD,
            Gtk.ScrollType.PAGE_BACKWARD,
            Gtk.ScrollType.PAGE_FORWARD,
            Gtk.ScrollType.START,
            Gtk.ScrollType.END,
        ):
            self._commit_seek(target)
        else:
            self._seek_debounce_id = GLib.timeout_add(90, self._commit_seek, target)
        return False

    def _commit_seek(self, target: float) -> bool:
        self._seek_debounce_id = None
        if self._cleaned_up:
            self._seeking = False
            return False
        self.player.seek(target)
        self._seek_guard_id = GLib.timeout_add(350, self._clear_seek_guard)
        self._schedule_hud_autohide()
        return False

    def _clear_seek_guard(self) -> bool:
        self._seek_guard_id = None
        self._seeking = False
        return False

    def _exit_player_to_browse(self) -> None:
        self._save_current_progress()
        if self._is_fullscreen:
            self.unfullscreen()
        self.root_stack.set_visible_child_name("browse")
        self.mini_bar.set_visible(self._current_stream is not None and self.player.state != "stopped")
        self._refresh_library()

    def _stop_and_clear_mini(self) -> None:
        self._save_current_progress()
        self.player.stop()
        self._current_stream = None
        self.mini_bar.set_visible(False)
        self._uninhibit_screensaver()

    # ------------------------------------------------------------------
    # Player Callbacks & HUD Visibility
    # ------------------------------------------------------------------
    def _on_player_paintable(self, paintable: Optional[object]) -> None:
        self._active_paintable = paintable
        self.video_picture.set_paintable(paintable)

    def _on_player_state_changed(self, state: str) -> None:
        if state == "playing":
            self.player_spinner.stop()
            self.player_spinner.set_visible(False)
            self.play_btn.set_icon_name("media-playback-pause-symbolic")
            self.mini_play_btn.set_icon_name("media-playback-pause-symbolic")
            self._schedule_hud_autohide()
            if not self._audio_only and self.root_stack.get_visible_child_name() == "player":
                self._inhibit_screensaver()
            else:
                self._uninhibit_screensaver()
        else:
            self.play_btn.set_icon_name("media-playback-start-symbolic")
            self.mini_play_btn.set_icon_name("media-playback-start-symbolic")
            self._uninhibit_screensaver()
            self._save_current_progress()

    def _on_player_buffering(self, pct: int) -> None:
        if pct < 100:
            self.player_spinner.set_visible(True)
            self.player_spinner.start()
        else:
            self.player_spinner.stop()
            self.player_spinner.set_visible(False)

    def _on_player_eos(self) -> None:
        self._set_hud_visible(True)
        self._uninhibit_screensaver()
        self._save_current_progress(at_end=True)

    def _on_player_error(self, err: str) -> None:
        self.player_spinner.stop()
        self.player_spinner.set_visible(False)
        self.toast_overlay.add_toast(Adw.Toast(title=err))
        self._uninhibit_screensaver()

    def _set_hud_visible(self, visible: bool) -> None:
        self._hud_visible = visible
        self.hud_top.set_visible(visible)
        self.hud_center.set_visible(visible)
        self.hud_bottom.set_visible(visible)

    def _toggle_hud(self) -> None:
        self._set_hud_visible(not self._hud_visible)
        if self._hud_visible:
            self._schedule_hud_autohide()

    def _schedule_hud_autohide(self) -> None:
        if self._hud_hide_timer_id is not None:
            try:
                GLib.source_remove(self._hud_hide_timer_id)
            except Exception:
                pass
            self._hud_hide_timer_id = None
        if self.player.state == "playing":
            self._hud_hide_timer_id = GLib.timeout_add(3500, self._autohide_hud_cb)

    def _autohide_hud_cb(self) -> bool:
        self._hud_hide_timer_id = None
        if self.player.state == "playing" and not self._seeking:
            self._set_hud_visible(False)
        return False

    def _on_fullscreen_changed(self, *_args) -> None:
        self._is_fullscreen = self.is_fullscreen()
        self.meta_scroll.set_visible(not self._is_fullscreen)
        self.stage_overlay.set_vexpand(self._is_fullscreen)
        self.stage_overlay.set_size_request(-1, -1 if self._is_fullscreen else 220)
        self.fs_btn.set_icon_name(
            "view-restore-symbolic" if self._is_fullscreen else "view-fullscreen-symbolic"
        )

    def _poll_player_position(self) -> bool:
        if self._cleaned_up:
            return False
        if self.player.state in ("playing", "paused"):
            pos, dur = self.player.query_position_duration()
            if dur > 0 and not self._seeking:
                self.seek_scale.set_range(0.0, dur)
                self.seek_scale.set_value(pos)
                self.pos_label.set_text(format_duration(pos) or "0:00")
                self.dur_label.set_text(format_duration(dur) or "0:00")
            self._history_save_tick += 1
            if self.player.state == "playing" and self._history_save_tick % 10 == 0:
                self._save_current_progress()
        return True

    def _save_current_progress(self, at_end: bool = False) -> None:
        item = self._current_item
        if not item or not item.video_id:
            return
        pos, dur = self.player.query_position_duration()
        if at_end:
            pos = 0.0
        final_dur = int(dur) if dur > 0 else item.duration
        if pos > 1.0 or at_end:
            self.db.upsert_history(
                video_id=item.video_id,
                title=item.title,
                channel=item.channel,
                channel_id=item.channel_id,
                duration=final_dur,
                thumb_url=item.thumbnail_url,
                position=pos,
                published=item.published,
            )

    # ------------------------------------------------------------------
    # Idle / Screensaver Inhibition During Active Video Playback
    # ------------------------------------------------------------------
    def _inhibit_screensaver(self) -> None:
        app = self.get_application()
        if self._inhibit_cookie == 0 and app is not None and self.get_realized():
            try:
                c = int(app.inhibit(self, Gtk.ApplicationInhibitFlags.IDLE, "Playing video"))
                if c > 0:
                    self._inhibit_cookie = c
            except Exception:
                pass
        if self._ss_cookie == 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                res = bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Inhibit",
                    GLib.Variant("(susu)", (APP_ID, 0, "Playing video", 8)),
                    GLib.VariantType("(u)"),
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
                self._ss_cookie = int(res.unpack()[0])
            except Exception:
                self._ss_cookie = 0

    def _uninhibit_screensaver(self) -> None:
        if self._inhibit_cookie > 0:
            app = self.get_application()
            if app is not None:
                try:
                    app.uninhibit(self._inhibit_cookie)
                except Exception:
                    pass
            self._inhibit_cookie = 0
        if self._ss_cookie > 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Uninhibit",
                    GLib.Variant("(u)", (self._ss_cookie,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
            except Exception:
                pass
            self._ss_cookie = 0

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if getattr(self, "_cleaned_up", False):
            return
        self._cleaned_up = True
        if hasattr(self, "db") and hasattr(self, "_current_item"):
            self._save_current_progress()
        if hasattr(self, "_ss_cookie"):
            self._uninhibit_screensaver()
        for attr in ("_hud_hide_timer_id", "_pos_timer_id", "_seek_debounce_id", "_seek_guard_id"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
                setattr(self, attr, None)
        if hasattr(self, "video_picture"):
            self.video_picture.set_paintable(None)
        self._active_paintable = None
        if hasattr(self, "player"):
            self.player.stop()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineTubeApp(Adw.Application):
    """Single-instance GTK4/Adwaita application for PineTube."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_url: Optional[str] = None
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

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()
        if len(args) > 1 and args[1].strip():
            self._initial_url = args[1].strip()
        self.activate()
        return 0

    def do_activate(self) -> None:
        self._ensure_css()
        win = self.get_active_window()
        if win is None:
            win = PineTubeWindow(self, initial_url=self._initial_url)
            self._initial_url = None
            win.present()
        else:
            if self._initial_url:
                vid = extract_video_id(self._initial_url)
                if vid:
                    win.play_video(VideoItem(video_id=vid, title="Loading video…"))
                self._initial_url = None
            win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineTubeWindow):
            win.cleanup()
        self.quit()

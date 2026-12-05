"""Mobile-first GTK4 + Libadwaita UI for PineCall AI Phone Agent (<= 360px width)."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME
from .call_controller import CallController
from .config import (
    PROVIDER_CHOICES,
    TTS_CHOICES,
    PineCallConfig,
    detect_pineide_gemini_key,
    provider_default_model,
)
from .db import MISSION_TEMPLATES, CallLog, ContactsResolver, IntentRule, Mission, PineCallDB
from .voice_engine import test_voice_api_connection


def _clear_box(box: Gtk.Box) -> None:
    ch = box.get_first_child()
    while ch is not None:
        nxt = ch.get_next_sibling()
        box.remove(ch)
        ch = nxt


def _priority_css(prio: str) -> str:
    p = (prio or "normal").lower()
    if p in ("critical", "high", "normal", "low"):
        return f"prio-{p}"
    return "prio-normal"


def _mission_status_css(status: str) -> str:
    if status == "completed":
        return "prio-ok"
    if status in ("needs_user", "failed"):
        return "prio-critical"
    if status in ("active", "retry_scheduled"):
        return "prio-high"
    if status == "queued":
        return "prio-normal"
    return "prio-low"


class PineCallWindow(Adw.ApplicationWindow):
    """Responsive 360x680 PineCall AI Phone Agent window."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        config: Optional[PineCallConfig] = None,
        db: Optional[PineCallDB] = None,
        controller: Optional[CallController] = None,
    ) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.config = config or PineCallConfig.load()
        self.db = db or PineCallDB()
        self.contacts = ContactsResolver()
        self.controller = controller or CallController(db=self.db, config=self.config, contacts=self.contacts)
        self.controller.on_state_updated = self._refresh_all_views

        self._call_filter = "all"
        self._filter_btns: Dict[str, Gtk.ToggleButton] = {}
        self._suppress_filter = False
        self._cleaned_up = False
        self._live_timer_id: Optional[int] = None

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pinecall-window")

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)
        self._refresh_all_views()

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toast_overlay.set_child(tv)
        self.set_content(self.toast_overlay)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="AI Call Agent"))

        self.screen_pill = Gtk.Button(tooltip_text="Toggle AI Call Screening (instead of voicemail)")
        self.screen_pill.connect("clicked", lambda *_: self._toggle_screening_quick())
        header.pack_start(self.screen_pill)

        sim_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Open Call Agent Simulator")
        sim_btn.connect("clicked", lambda *_: self.open_simulator_dialog())
        header.pack_end(sim_btn)

        tv.add_top_bar(header)

        root_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Collapsible Live Active Call Banner
        self.live_banner = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            margin_top=6,
            margin_start=8,
            margin_end=8,
        )
        self.live_banner.add_css_class("active-call-banner")
        self.live_banner.set_visible(False)

        live_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.live_phase_badge = Gtk.Label(label="ACTIVE")
        self.live_phase_badge.add_css_class("badge-pill")
        self.live_phase_badge.add_css_class("prio-normal")
        self.live_caller_lbl = Gtk.Label(label="Active Call", xalign=0, hexpand=True, wrap=True)
        self.live_caller_lbl.add_css_class("heading")
        self.live_timer_lbl = Gtk.Label(label="00:00")
        self.live_timer_lbl.add_css_class("dim-label")
        live_top.append(self.live_phase_badge)
        live_top.append(self.live_caller_lbl)
        live_top.append(self.live_timer_lbl)
        self.live_banner.append(live_top)

        self.live_transcript_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.live_transcript_lbl.add_css_class("transcript-box")
        self.live_banner.append(self.live_transcript_lbl)

        whisper_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.whisper_entry = Gtk.Entry(placeholder_text="Whisper or type simulated caller reply…", hexpand=True)
        self.whisper_entry.connect("activate", lambda *_: self._send_banner_text())
        self.whisper_send_btn = Gtk.Button(label="Send")
        self.whisper_send_btn.add_css_class("compact-btn")
        self.whisper_send_btn.connect("clicked", lambda *_: self._send_banner_text())
        whisper_row.append(self.whisper_entry)
        whisper_row.append(self.whisper_send_btn)
        self.live_banner.append(whisper_row)

        live_act_scr = Gtk.ScrolledWindow()
        live_act_scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        live_act_scr.set_propagate_natural_height(True)
        live_acts = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self.listen_btn = Gtk.ToggleButton(label="Listen")
        self.listen_btn.add_css_class("chip-btn")
        self.listen_btn.connect("toggled", self._on_listen_toggled)

        dtmf_btn = Gtk.Button(label="DTMF")
        dtmf_btn.add_css_class("chip-btn")
        dtmf_btn.connect("clicked", lambda *_: self.open_dtmf_dialog())

        takeover_btn = Gtk.Button(label="Take Over")
        takeover_btn.add_css_class("suggested-action")
        takeover_btn.add_css_class("chip-btn")
        takeover_btn.connect("clicked", lambda *_: self.controller.take_over_active_call())

        hangup_btn = Gtk.Button(label="Hang Up")
        hangup_btn.add_css_class("destructive-action")
        hangup_btn.add_css_class("chip-btn")
        hangup_btn.connect("clicked", lambda *_: self.controller.hangup_active_call())

        for w in (self.listen_btn, dtmf_btn, takeover_btn, hangup_btn):
            live_acts.append(w)
        live_act_scr.set_child(live_acts)
        self.live_banner.append(live_act_scr)
        root_vbox.append(self.live_banner)

        self.view_stack = Adw.ViewStack(vexpand=True)
        root_vbox.append(self.view_stack)
        tv.set_content(root_vbox)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        tv.add_bottom_bar(self.switcher_bar)

        self._build_calls_tab()
        self._build_missions_tab()
        self._build_rules_tab()
        self._build_settings_tab()

    # ------------------------------------------------------------------
    # Tab 1: Screened Calls & Inbox
    # ------------------------------------------------------------------
    def _build_calls_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        # Screening Control Card
        scard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scard.add_css_class("pinecall-card")

        srow1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        stxt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        stitle = Gtk.Label(label="AI Voicemail Replacement", xalign=0, wrap=True)
        stitle.add_css_class("heading")
        self.screen_sub = Gtk.Label(label="", xalign=0, wrap=True)
        self.screen_sub.add_css_class("dim-label")
        stxt.append(stitle)
        stxt.append(self.screen_sub)
        self.screen_switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=self.config.screening_enabled)
        self.screen_switch.connect("notify::active", self._on_screening_switch)
        srow1.append(stxt)
        srow1.append(self.screen_switch)
        scard.append(srow1)

        srow2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dlbl = Gtk.Label(label="Ring Delay (s):", xalign=0, hexpand=True)
        dlbl.add_css_class("dim-label")
        self.delay_spin = Gtk.SpinButton.new_with_range(0, 45, 1)
        self.delay_spin.set_value(self.config.ring_delay_seconds)
        self.delay_spin.connect("value-changed", self._on_delay_changed)
        self.daemon_btn = Gtk.Button(label="BG Service")
        self.daemon_btn.add_css_class("chip-btn")
        self.daemon_btn.connect("clicked", lambda *_: self._toggle_daemon_service())
        srow2.append(dlbl)
        srow2.append(self.delay_spin)
        srow2.append(self.daemon_btn)
        scard.append(srow2)
        outer.append(scard)

        # Priority Filter Chips
        fscroll = Gtk.ScrolledWindow()
        fscroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        fscroll.set_propagate_natural_height(True)
        fbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for key, label in (("all", "All"), ("urgent", "Urgent"), ("incoming", "Screened"), ("outgoing", "Missions")):
            btn = Gtk.ToggleButton(label=label, active=(key == "all"))
            btn.add_css_class("chip-btn")
            btn.connect("toggled", self._on_call_filter_toggled, key)
            self._filter_btns[key] = btn
            fbox.append(btn)
        fscroll.set_child(fbox)
        outer.append(fscroll)

        self.calls_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.calls_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "calls", "Calls", "call-start-symbolic")

    # ------------------------------------------------------------------
    # Tab 2: Outbound Call Missions
    # ------------------------------------------------------------------
    def _build_missions_tab(self) -> None:
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=10,
            margin_end=10,
        )

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        new_btn = Gtk.Button(label="+ New Call Mission", hexpand=True)
        new_btn.add_css_class("suggested-action")
        new_btn.add_css_class("compact-btn")
        new_btn.connect("clicked", lambda *_: self.open_new_mission_dialog())
        top_bar.append(new_btn)
        outer.append(top_bar)

        tpl_lbl = Gtk.Label(label="Quick Mission Templates", xalign=0)
        tpl_lbl.add_css_class("dim-label")
        outer.append(tpl_lbl)

        tscroll = Gtk.ScrolledWindow()
        tscroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tscroll.set_propagate_natural_height(True)
        tbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for kind, title, prompt, criteria in MISSION_TEMPLATES:
            b = Gtk.Button(label=title)
            b.add_css_class("chip-btn")
            b.connect(
                "clicked",
                lambda *_a, k=kind, t=title, p=prompt, c=criteria: self.open_new_mission_dialog(
                    preset_kind=k, preset_title=t, preset_prompt=p, preset_criteria=c
                ),
            )
            tbox.append(b)
        tscroll.set_child(tbox)
        outer.append(tscroll)

        self.missions_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.missions_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "missions", "Missions", "send-to-symbolic")

    # ------------------------------------------------------------------
    # Tab 3: User Background Knowledge & Intent Rules
    # ------------------------------------------------------------------
    def _build_rules_tab(self) -> None:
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

        # Background Knowledge Card
        kcard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        kcard.add_css_class("pinecall-card")
        khdr = Gtk.Label(label="User Background Knowledge", xalign=0)
        khdr.add_css_class("heading")
        kcard.append(khdr)

        self.user_name_entry = Gtk.Entry(placeholder_text="Your name (e.g. Alex)", text=self.config.user_name)
        self.callback_entry = Gtk.Entry(
            placeholder_text="Callback hours (e.g. Weekdays after 17:30)",
            text=self.config.preferred_callback_times,
        )
        self.kb_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.kb_view.get_buffer().set_text(self.config.background_knowledge)
        kb_scr = Gtk.ScrolledWindow()
        kb_scr.set_min_content_height(92)
        kb_scr.set_max_content_height(140)
        kb_scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        kb_scr.set_child(self.kb_view)

        save_kb_btn = Gtk.Button(label="Save Knowledge")
        save_kb_btn.add_css_class("suggested-action")
        save_kb_btn.add_css_class("compact-btn")
        save_kb_btn.connect("clicked", lambda *_: self._save_knowledge())

        for w in (
            Gtk.Label(label="Your Name", xalign=0),
            self.user_name_entry,
            Gtk.Label(label="Preferred Callback Times", xalign=0),
            self.callback_entry,
            Gtk.Label(label="Background Context & Standing Instructions", xalign=0),
            kb_scr,
            save_kb_btn,
        ):
            if isinstance(w, Gtk.Label):
                w.add_css_class("dim-label")
            kcard.append(w)
        body.append(kcard)

        rhdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        rlbl = Gtk.Label(label="Priority & Intention Rules", xalign=0, hexpand=True)
        rlbl.add_css_class("heading")
        add_rbtn = Gtk.Button(label="+ Add Rule")
        add_rbtn.add_css_class("chip-btn")
        add_rbtn.connect("clicked", lambda *_: self.open_rule_dialog())
        rhdr_row.append(rlbl)
        rhdr_row.append(add_rbtn)
        body.append(rhdr_row)

        self.rules_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.append(self.rules_list)

        self.view_stack.add_titled_with_icon(outer, "rules", "Rules", "avatar-default-symbolic")

    # ------------------------------------------------------------------
    # Tab 4: Voice Model API Settings
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> None:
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
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scr.set_child(box)
        outer.append(scr)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("pinecall-card")

        card.append(Gtk.Label(label="Voice Model Provider", xalign=0))
        prov_labels = [lbl for _, lbl in PROVIDER_CHOICES]
        self.prov_dd = Gtk.DropDown.new_from_strings(prov_labels)
        cur_p_idx = next((i for i, (k, _) in enumerate(PROVIDER_CHOICES) if k == self.config.provider), 0)
        self.prov_dd.set_selected(cur_p_idx)
        self.prov_dd.connect("notify::selected", self._on_provider_changed)
        card.append(self.prov_dd)

        card.append(Gtk.Label(label="API Key (stored locally mode 0600)", xalign=0))
        key_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.api_key_entry = Gtk.PasswordEntry(hexpand=True)
        self.api_key_entry.set_property("show-peek-icon", True)
        if self.config.api_key:
            self.api_key_entry.set_text(self.config.api_key)
        import_btn = Gtk.Button(label="PineIDE", tooltip_text="Import Gemini key from PineIDE")
        import_btn.add_css_class("chip-btn")
        import_btn.connect("clicked", lambda *_: self._import_pineide_key())
        key_row.append(self.api_key_entry)
        key_row.append(import_btn)
        card.append(key_row)

        self.model_entry = Gtk.Entry(text=self.config.model, placeholder_text="Model name")
        self.voice_entry = Gtk.Entry(text=self.config.voice_name, placeholder_text="Voice (e.g. Aoede / alloy)")
        self.base_url_entry = Gtk.Entry(text=self.config.base_url, placeholder_text="https://api.openai.com/v1")

        tts_labels = [lbl for _, lbl in TTS_CHOICES]
        self.tts_dd = Gtk.DropDown.new_from_strings(tts_labels)
        cur_t_idx = next((i for i, (k, _) in enumerate(TTS_CHOICES) if k == self.config.tts_provider), 0)
        self.tts_dd.set_selected(cur_t_idx)

        self.tts_voice_entry = Gtk.Entry(text=self.config.tts_voice, placeholder_text="Piper .onnx path or ElevenLabs ID")
        self.unknown_only_sw = Gtk.CheckButton(label="Only AI-screen callers NOT in PineContacts")
        self.unknown_only_sw.set_active(self.config.screen_unknown_only)

        self.max_hold_spin = Gtk.SpinButton.new_with_range(1, 180, 1)
        self.max_hold_spin.set_value(self.config.default_max_hold_minutes)
        self.retry_min_spin = Gtk.SpinButton.new_with_range(1, 120, 1)
        self.retry_min_spin.set_value(self.config.default_retry_interval_minutes)

        for lbl_t, w in (
            ("Model ID", self.model_entry),
            ("Voice Name", self.voice_entry),
            ("OpenAI-Compatible Base URL", self.base_url_entry),
            ("TTS Fallback / Turn Engine", self.tts_dd),
            ("TTS Model Path / Voice ID", self.tts_voice_entry),
        ):
            lbl = Gtk.Label(label=lbl_t, xalign=0)
            lbl.add_css_class("dim-label")
            card.append(lbl)
            card.append(w)

        card.append(self.unknown_only_sw)

        hold_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hlbl = Gtk.Label(label="Default Max Hold (min):", xalign=0, hexpand=True)
        hlbl.add_css_class("dim-label")
        hold_row.append(hlbl)
        hold_row.append(self.max_hold_spin)
        card.append(hold_row)

        ret_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        rlbl = Gtk.Label(label="Retry Interval (min):", xalign=0, hexpand=True)
        rlbl.add_css_class("dim-label")
        ret_row.append(rlbl)
        ret_row.append(self.retry_min_spin)
        card.append(ret_row)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        save_btn = Gtk.Button(label="Save Settings", hexpand=True)
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("compact-btn")
        save_btn.connect("clicked", lambda *_: self._save_settings())

        test_btn = Gtk.Button(label="Test Stack")
        test_btn.add_css_class("compact-btn")
        test_btn.connect("clicked", lambda *_: self._run_stack_test())
        btn_row.append(save_btn)
        btn_row.append(test_btn)
        card.append(btn_row)

        self.test_status_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.test_status_lbl.add_css_class("dim-label")
        card.append(self.test_status_lbl)

        box.append(card)
        self.view_stack.add_titled_with_icon(outer, "settings", "Settings", "emblem-system-symbolic")

    # ------------------------------------------------------------------
    # Refresh & Event Handlers
    # ------------------------------------------------------------------
    def _on_active_changed(self, *_args) -> None:
        if self._cleaned_up:
            return
        act = self.controller.get_active_snapshot()
        if self.props.is_active and act is not None and self._live_timer_id is None:
            self._live_timer_id = GLib.timeout_add_seconds(1, self._tick_live_banner)
        elif not self.props.is_active and self._live_timer_id is not None:
            try:
                GLib.source_remove(self._live_timer_id)
            except Exception:
                pass
            self._live_timer_id = None

    def _tick_live_banner(self) -> bool:
        if self._cleaned_up:
            self._live_timer_id = None
            return False
        act = self.controller.get_active_snapshot()
        if act is None:
            self._live_timer_id = None
            return False
        elapsed = max(0, int(time.monotonic() - act.started_monotonic))
        mm, ss = divmod(elapsed, 60)
        self.live_timer_lbl.set_text(f"{mm:02d}:{ss:02d}")
        return True

    def _refresh_all_views(self) -> None:
        if self._cleaned_up:
            return
        self._refresh_header_and_banner()
        self._render_calls_list()
        self._render_missions_list()
        self._render_rules_list()

    def _refresh_header_and_banner(self) -> None:
        self.screen_pill.remove_css_class("screen-on-pill")
        self.screen_pill.remove_css_class("screen-off-pill")
        if self.config.screening_enabled:
            self.screen_pill.add_css_class("screen-on-pill")
            self.screen_pill.set_label("AI ON")
            self.screen_sub.set_text(
                f"Answers incoming calls after {self.config.ring_delay_seconds}s ring delay instead of voicemail."
            )
        else:
            self.screen_pill.add_css_class("screen-off-pill")
            self.screen_pill.set_label("AI OFF")
            self.screen_sub.set_text("Incoming call screening paused (tap AI ON to enable).")

        daemon_active = self._is_daemon_active()
        self.daemon_btn.set_label("BG: ON" if daemon_active else "BG: OFF")

        act = self.controller.get_active_snapshot()
        if act is None:
            self.live_banner.set_visible(False)
            if self._live_timer_id is not None:
                try:
                    GLib.source_remove(self._live_timer_id)
                except Exception:
                    pass
                self._live_timer_id = None
            return

        self.live_banner.set_visible(True)
        self.live_banner.remove_css_class("active-call-banner")
        self.live_banner.remove_css_class("active-hold-banner")
        self.live_banner.add_css_class("active-hold-banner" if act.phase == "on_hold" else "active-call-banner")

        who = act.contact_name or act.number
        tag = f"[SIM] {who}" if act.simulated else who
        if act.mission:
            tag = f"{tag} — {act.mission.title}"
        self.live_caller_lbl.set_text(tag)
        self.live_phase_badge.set_label(act.phase.replace("_", " ").upper())

        tail = act.transcript[-3:]
        if tail:
            txt = "\n".join(f"{t['speaker']}: {t['text']}" for t in tail)
        else:
            txt = "Waiting for audio / speech…"
        self.live_transcript_lbl.set_text(txt)
        if self.props.is_active and self._live_timer_id is None:
            self._live_timer_id = GLib.timeout_add_seconds(1, self._tick_live_banner)

    def _toggle_screening_quick(self) -> None:
        self.screen_switch.set_active(not self.config.screening_enabled)

    def _on_screening_switch(self, sw: Gtk.Switch, *_args) -> None:
        self.config.screening_enabled = bool(sw.get_active())
        self.config.save()
        self.controller.update_config(self.config)
        self._refresh_header_and_banner()

    def _on_delay_changed(self, spin: Gtk.SpinButton) -> None:
        self.config.ring_delay_seconds = int(spin.get_value())
        self.config.save()
        self.controller.update_config(self.config)
        self._refresh_header_and_banner()

    def _is_daemon_active(self) -> bool:
        try:
            p = subprocess.run(
                ["systemctl", "--user", "is-active", "pinecall-daemon.service"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return p.stdout.strip() == "active"
        except Exception:
            return False

    def _toggle_daemon_service(self) -> None:
        active = self._is_daemon_active()
        action = "disable" if active else "enable"
        subprocess.run(
            ["systemctl", "--user", action, "--now", "pinecall-daemon.service"],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        self._refresh_header_and_banner()
        self.toast_overlay.add_toast(
            Adw.Toast(title="Background daemon disabled" if active else "Background daemon enabled")
        )

    def _send_banner_text(self) -> None:
        txt = self.whisper_entry.get_text().strip()
        if not txt:
            return
        self.whisper_entry.set_text("")
        act = self.controller.get_active_snapshot()
        if act is None:
            return
        if act.simulated:
            self.controller.send_simulated_caller_text(txt)
        else:
            self.controller.inject_whisper(txt)

    def _on_listen_toggled(self, btn: Gtk.ToggleButton) -> None:
        self.controller.set_monitor_audio(bool(btn.get_active()))

    def _on_call_filter_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if self._suppress_filter:
            return
        if not btn.get_active():
            if self._call_filter == key:
                self._suppress_filter = True
                btn.set_active(True)
                self._suppress_filter = False
            return
        self._suppress_filter = True
        for k, b in self._filter_btns.items():
            b.set_active(k == key)
        self._suppress_filter = False
        self._call_filter = key
        self._render_calls_list()

    def _render_calls_list(self) -> None:
        _clear_box(self.calls_list)
        logs = self.db.list_call_logs(limit=60)
        if self._call_filter == "urgent":
            logs = [c for c in logs if c.priority in ("high", "critical")]
        elif self._call_filter == "incoming":
            logs = [c for c in logs if c.direction in ("incoming", "simulated") and not c.mission_id]
        elif self._call_filter == "outgoing":
            logs = [c for c in logs if c.mission_id is not None or c.direction == "outgoing"]

        if not logs:
            empty = Gtk.Label(
                label="No screened calls yet. Enable AI ON or run a Dry-Run Simulation from the header.",
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("dim-label")
            self.calls_list.append(empty)
            return

        for entry in logs:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("pinecall-card")

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pbadge = Gtk.Label(label=entry.priority.upper())
            pbadge.add_css_class("badge-pill")
            pbadge.add_css_class(_priority_css(entry.priority))

            who = entry.contact_name or entry.number or "Unknown"
            tlbl = Gtk.Label(label=f"{who} · {entry.headline or entry.status}", xalign=0, hexpand=True, wrap=True)
            tlbl.add_css_class("heading")

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Call Log")
            del_btn.add_css_class("flat")
            del_btn.connect("clicked", lambda *_a, cid=entry.id: (cid and self.db.delete_call_log(cid), self._render_calls_list()))

            top.append(pbadge)
            top.append(tlbl)
            top.append(del_btn)
            card.append(top)

            if entry.summary:
                slbl = Gtk.Label(label=entry.summary, xalign=0, wrap=True)
                card.append(slbl)

            meta = Gtk.Label(
                label=f"{entry.direction} · {entry.duration_sec}s · {entry.started_at}",
                xalign=0,
                wrap=True,
            )
            meta.add_css_class("dim-label")
            card.append(meta)

            view_btn = Gtk.Button(label="View Full Transcript & Actions")
            view_btn.add_css_class("chip-btn")
            view_btn.connect("clicked", lambda *_a, item=entry: self._open_call_detail_dialog(item))
            card.append(view_btn)
            self.calls_list.append(card)

    def _render_missions_list(self) -> None:
        _clear_box(self.missions_list)
        missions = self.db.list_missions()
        if not missions:
            empty = Gtk.Label(
                label="No call missions queued. Tap '+ New Call Mission' or pick a template above.",
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("dim-label")
            self.missions_list.append(empty)
            return

        for m in missions:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            card.add_css_class("pinecall-card")

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            st_lbl = Gtk.Label(label=m.status.replace("_", " ").upper())
            st_lbl.add_css_class("badge-pill")
            st_lbl.add_css_class(_mission_status_css(m.status))

            title = Gtk.Label(label=m.title, xalign=0, hexpand=True, wrap=True)
            title.add_css_class("heading")
            top.append(st_lbl)
            top.append(title)
            card.append(top)

            tgt = Gtk.Label(
                label=f"To: {m.target_name or m.target_number} ({m.target_number}) · Attempts {m.attempts}/{m.max_retries}",
                xalign=0,
                wrap=True,
            )
            tgt.add_css_class("dim-label")
            card.append(tgt)

            prompt_lbl = Gtk.Label(label=m.mission_prompt, xalign=0, wrap=True)
            card.append(prompt_lbl)

            if m.result_summary or m.collected_info:
                res_lbl = Gtk.Label(
                    label=f"Result: {m.result_summary or ''} {m.collected_info or ''}".strip(),
                    xalign=0,
                    wrap=True,
                )
                res_lbl.add_css_class("dim-label")
                card.append(res_lbl)

            act_scr = Gtk.ScrolledWindow()
            act_scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            act_scr.set_propagate_natural_height(True)
            arow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

            dial_btn = Gtk.Button(label="Dial Now")
            dial_btn.add_css_class("suggested-action")
            dial_btn.add_css_class("chip-btn")
            dial_btn.connect("clicked", lambda *_a, mid=m.id: self._dial_mission_now(mid))

            sim_btn = Gtk.Button(label="Dry-Run")
            sim_btn.add_css_class("chip-btn")
            sim_btn.connect("clicked", lambda *_a, mis=m: self._simulate_mission(mis))

            pause_lbl = "Resume" if m.status in ("paused", "failed") else "Pause"
            pause_btn = Gtk.Button(label=pause_lbl)
            pause_btn.add_css_class("chip-btn")
            pause_btn.connect("clicked", lambda *_a, mis=m: self._toggle_mission_pause(mis))

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Mission")
            del_btn.add_css_class("flat")
            del_btn.connect("clicked", lambda *_a, mid=m.id: (mid and self.db.delete_mission(mid), self._render_missions_list()))

            for w in (dial_btn, sim_btn, pause_btn, del_btn):
                arow.append(w)
            act_scr.set_child(arow)
            card.append(act_scr)
            self.missions_list.append(card)

    def _render_rules_list(self) -> None:
        _clear_box(self.rules_list)
        for rule in self.db.list_rules(enabled_only=False):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("pinecall-card")

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pb = Gtk.Label(label=rule.priority.upper())
            pb.add_css_class("badge-pill")
            pb.add_css_class(_priority_css(rule.priority))

            name_lbl = Gtk.Label(label=rule.name, xalign=0, hexpand=True, wrap=True)
            name_lbl.add_css_class("heading")

            sw = Gtk.Switch(active=rule.enabled, valign=Gtk.Align.CENTER)
            sw.connect(
                "notify::active",
                lambda s, _p, rid=rule.id: (rid and self.db.set_rule_enabled(rid, bool(s.get_active()))),
            )
            top.append(pb)
            top.append(name_lbl)
            top.append(sw)
            card.append(top)

            kw_lbl = Gtk.Label(label=f"Keywords: {rule.keywords}", xalign=0, wrap=True)
            kw_lbl.add_css_class("dim-label")
            card.append(kw_lbl)

            gd_lbl = Gtk.Label(label=f"[{rule.action}] {rule.guidance}", xalign=0, wrap=True)
            card.append(gd_lbl)

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ebtn = Gtk.Button(label="Edit")
            ebtn.add_css_class("chip-btn")
            ebtn.connect("clicked", lambda *_a, r=rule: self.open_rule_dialog(r))
            dbtn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Rule")
            dbtn.add_css_class("flat")
            dbtn.connect("clicked", lambda *_a, rid=rule.id: (rid and self.db.delete_rule(rid), self._render_rules_list()))
            row.append(ebtn)
            row.append(dbtn)
            card.append(row)
            self.rules_list.append(card)

    # ------------------------------------------------------------------
    # Actions & Dialogs
    # ------------------------------------------------------------------
    def _save_knowledge(self) -> None:
        buf = self.kb_view.get_buffer()
        start, end = buf.get_bounds()
        self.config.user_name = self.user_name_entry.get_text().strip()
        self.config.preferred_callback_times = self.callback_entry.get_text().strip()
        self.config.background_knowledge = buf.get_text(start, end, True).strip()
        self.config.save()
        self.controller.update_config(self.config)
        self.toast_overlay.add_toast(Adw.Toast(title="Background knowledge saved"))

    def _on_provider_changed(self, dd: Gtk.DropDown, *_args) -> None:
        idx = dd.get_selected()
        if 0 <= idx < len(PROVIDER_CHOICES):
            prov = PROVIDER_CHOICES[idx][0]
            self.model_entry.set_text(provider_default_model(prov))

    def _import_pineide_key(self) -> None:
        key = detect_pineide_gemini_key()
        if not key:
            self.toast_overlay.add_toast(Adw.Toast(title="No PineIDE Gemini key found"))
            return
        self.api_key_entry.set_text(key)
        self.toast_overlay.add_toast(Adw.Toast(title="Imported Gemini key from PineIDE (save settings to store)"))

    def _save_settings(self) -> None:
        p_idx = self.prov_dd.get_selected()
        t_idx = self.tts_dd.get_selected()
        if 0 <= p_idx < len(PROVIDER_CHOICES):
            self.config.provider = PROVIDER_CHOICES[p_idx][0]
        if 0 <= t_idx < len(TTS_CHOICES):
            self.config.tts_provider = TTS_CHOICES[t_idx][0]
        self.config.api_key = self.api_key_entry.get_text().strip()
        self.config.model = self.model_entry.get_text().strip() or provider_default_model(self.config.provider)
        self.config.voice_name = self.voice_entry.get_text().strip() or "Aoede"
        self.config.base_url = self.base_url_entry.get_text().strip() or "https://api.openai.com/v1"
        self.config.tts_voice = self.tts_voice_entry.get_text().strip()
        self.config.screen_unknown_only = bool(self.unknown_only_sw.get_active())
        self.config.default_max_hold_minutes = int(self.max_hold_spin.get_value())
        self.config.default_retry_interval_minutes = int(self.retry_min_spin.get_value())
        self.config.save()
        self.controller.update_config(self.config)
        self.toast_overlay.add_toast(Adw.Toast(title="Voice API settings saved (0600)"))

    def _run_stack_test(self) -> None:
        self._save_settings()
        self.test_status_lbl.set_text("Testing Voice API, RT5640 mixer & ModemManager…")

        def work() -> None:
            ok_api, msg_api = test_voice_api_connection(self.config)
            ok_mix, msg_mix = self.controller.bridge.probe_controls()
            ok_mm, msg_mm = self.controller.modem.get_modem_summary()
            summary = f"API: {msg_api}\nMixer: {msg_mix}\nModem: {msg_mm}"
            GLib.idle_add(lambda: (self.test_status_lbl.set_text(summary), False)[1])

        threading.Thread(target=work, daemon=True).start()

    def _dial_mission_now(self, mission_id: Optional[int]) -> None:
        ok, msg = self.controller.start_mission_now(mission_id)
        self.toast_overlay.add_toast(Adw.Toast(title=msg))
        self._refresh_all_views()

    def _simulate_mission(self, mission: Mission) -> None:
        ok, msg = self.controller.start_simulated_call(
            mode="mission",
            number=mission.target_number,
            contact_name=mission.target_name,
            mission=mission,
        )
        self.toast_overlay.add_toast(Adw.Toast(title=msg))
        self._refresh_all_views()

    def _toggle_mission_pause(self, m: Mission) -> None:
        if m.status in ("paused", "failed"):
            m.status = "queued"
            m.attempts = 0
            m.next_retry_at = ""
        else:
            m.status = "paused"
        self.db.upsert_mission(m)
        self._render_missions_list()

    def _open_call_detail_dialog(self, entry: CallLog) -> None:
        dlg = Adw.Dialog(title=entry.contact_name or entry.number or "Call Summary")
        dlg.set_content_width(340)
        dlg.set_content_height(480)

        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)

        for hdr, val in (
            ("Priority / Status", f"{entry.priority.upper()} · {entry.status} ({entry.duration_sec}s)"),
            ("Summary", entry.summary or "—"),
            ("Action Items", entry.action_items or "—"),
        ):
            h = Gtk.Label(label=hdr, xalign=0)
            h.add_css_class("heading")
            v = Gtk.Label(label=val, xalign=0, wrap=True)
            box.append(h)
            box.append(v)

        th = Gtk.Label(label="Transcript", xalign=0)
        th.add_css_class("heading")
        box.append(th)
        txt = "\n".join(f"{t.get('speaker', '?')}: {t.get('text', '')}" for t in entry.transcript) or "No transcript."
        tlbl = Gtk.Label(label=txt, xalign=0, wrap=True)
        tlbl.add_css_class("transcript-box")
        box.append(tlbl)

        scr.set_child(box)
        tv.set_content(scr)
        dlg.set_child(tv)
        dlg.present(self)

    def open_new_mission_dialog(
        self,
        *,
        preset_kind: str = "custom",
        preset_title: str = "",
        preset_prompt: str = "",
        preset_criteria: str = "",
    ) -> None:
        dlg = Adw.Dialog(title="New Outbound Call Mission")
        dlg.set_content_width(340)
        dlg.set_content_height(540)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        queue_btn = Gtk.Button(label="Queue Call")
        queue_btn.add_css_class("suggested-action")
        hb.pack_end(queue_btn)
        tv.add_top_bar(hb)

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)

        user_n = self.config.user_name.strip() or "the user"
        cb_t = self.config.preferred_callback_times.strip() or "weekdays"
        rendered_prompt = preset_prompt.format(user_name=user_n, callback_times=cb_t) if preset_prompt else ""

        title_e = Gtk.Entry(text=preset_title, placeholder_text="Mission title (e.g. DHL Held Parcel)")
        name_e = Gtk.Entry(placeholder_text="Recipient / Business name")
        num_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        num_e = Gtk.Entry(placeholder_text="+44...", hexpand=True)
        pick_btn = Gtk.Button(label="Contacts", tooltip_text="Pick from PineContacts")
        pick_btn.add_css_class("chip-btn")
        num_row.append(num_e)
        num_row.append(pick_btn)

        prompt_tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        prompt_tv.get_buffer().set_text(rendered_prompt)
        pscr = Gtk.ScrolledWindow()
        pscr.set_min_content_height(96)
        pscr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        pscr.set_child(prompt_tv)

        crit_e = Gtk.Entry(text=preset_criteria, placeholder_text="What confirms success? (date, ref#, extension)")

        retry_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        max_ret_sp = Gtk.SpinButton.new_with_range(0, 20, 1)
        max_ret_sp.set_value(self.config.default_max_retries)
        ret_int_sp = Gtk.SpinButton.new_with_range(1, 120, 1)
        ret_int_sp.set_value(self.config.default_retry_interval_minutes)
        retry_row.append(Gtk.Label(label="Retries:"))
        retry_row.append(max_ret_sp)
        retry_row.append(Gtk.Label(label="Every(m):"))
        retry_row.append(ret_int_sp)

        hold_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hold_sp = Gtk.SpinButton.new_with_range(1, 180, 1)
        hold_sp.set_value(self.config.default_max_hold_minutes)
        hold_row.append(Gtk.Label(label="Max Hold Patience (min):", xalign=0, hexpand=True))
        hold_row.append(hold_sp)

        def on_pick_contact(*_args) -> None:
            cands = self.contacts.list_callable_contacts()
            if not cands:
                self.toast_overlay.add_toast(Adw.Toast(title="No phone numbers found in PineContacts"))
                return
            pdlg = Adw.Dialog(title="Pick PineContact")
            pdlg.set_content_width(320)
            pdlg.set_content_height(380)
            ptv = Adw.ToolbarView()
            ptv.add_top_bar(Adw.HeaderBar())
            ps = Gtk.ScrolledWindow(vexpand=True)
            pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8, margin_start=10, margin_end=10)
            for cname, cnum, ccomp in cands:
                lbl = f"{cname} ({cnum})" + (f" · {ccomp}" if ccomp else "")
                b = Gtk.Button(label=lbl)
                b.add_css_class("chip-btn")
                b.connect(
                    "clicked",
                    lambda *_a, n=cname, p=cnum: (name_e.set_text(n), num_e.set_text(p), pdlg.close()),
                )
                pbox.append(b)
            ps.set_child(pbox)
            ptv.set_content(ps)
            pdlg.set_child(ptv)
            pdlg.present(self)

        pick_btn.connect("clicked", on_pick_contact)

        for w in (
            Gtk.Label(label="Title", xalign=0),
            title_e,
            Gtk.Label(label="Target Name", xalign=0),
            name_e,
            Gtk.Label(label="Phone Number", xalign=0),
            num_row,
            Gtk.Label(label="Mission Instructions (AI Goal)", xalign=0),
            pscr,
            Gtk.Label(label="Success Criteria", xalign=0),
            crit_e,
            retry_row,
            hold_row,
        ):
            if isinstance(w, Gtk.Label):
                w.add_css_class("dim-label")
            box.append(w)

        def save_mission(*_args) -> None:
            num = num_e.get_text().strip()
            buf = prompt_tv.get_buffer()
            s, e = buf.get_bounds()
            pr = buf.get_text(s, e, True).strip()
            if not num or not pr:
                self.toast_overlay.add_toast(Adw.Toast(title="Enter phone number and mission prompt"))
                return
            m = Mission(
                id=None,
                title=title_e.get_text().strip() or (name_e.get_text().strip() or num),
                target_name=name_e.get_text().strip(),
                target_number=num,
                mission_prompt=pr,
                success_criteria=crit_e.get_text().strip(),
                template_kind=preset_kind,
                status="queued",
                max_retries=int(max_ret_sp.get_value()),
                retry_interval_min=int(ret_int_sp.get_value()),
                max_hold_min=int(hold_sp.get_value()),
            )
            self.db.upsert_mission(m)
            dlg.close()
            self._render_missions_list()
            self.toast_overlay.add_toast(Adw.Toast(title="Mission queued for agent"))

        queue_btn.connect("clicked", save_mission)
        scr.set_child(box)
        tv.set_content(scr)
        dlg.set_child(tv)
        dlg.present(self)

    def open_rule_dialog(self, existing: Optional[IntentRule] = None) -> None:
        dlg = Adw.Dialog(title="Edit Intent Rule" if existing else "New Intent Rule")
        dlg.set_content_width(340)
        dlg.set_content_height(460)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        hb.pack_end(save_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
        name_e = Gtk.Entry(text=existing.name if existing else "", placeholder_text="Rule name (e.g. DHL Deliveries)")
        kw_e = Gtk.Entry(text=existing.keywords if existing else "", placeholder_text="Comma keywords: dhl, parcel, customs")

        prios = ["critical", "high", "normal", "low"]
        p_dd = Gtk.DropDown.new_from_strings(prios)
        if existing and existing.priority in prios:
            p_dd.set_selected(prios.index(existing.priority))
        else:
            p_dd.set_selected(1)

        actions = ["notify_urgent", "take_message", "decline_end", "screen"]
        a_dd = Gtk.DropDown.new_from_strings(actions)
        if existing and existing.action in actions:
            a_dd.set_selected(actions.index(existing.action))

        guide_tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        guide_tv.get_buffer().set_text(existing.guidance if existing else "")
        gscr = Gtk.ScrolledWindow(vexpand=True)
        gscr.set_min_content_height(90)
        gscr.set_child(guide_tv)

        for w in (
            Gtk.Label(label="Rule Name", xalign=0),
            name_e,
            Gtk.Label(label="Trigger Keywords", xalign=0),
            kw_e,
            Gtk.Label(label="Priority", xalign=0),
            p_dd,
            Gtk.Label(label="Agent Action", xalign=0),
            a_dd,
            Gtk.Label(label="AI Instructions for Matching Calls", xalign=0),
            gscr,
        ):
            if isinstance(w, Gtk.Label):
                w.add_css_class("dim-label")
            box.append(w)

        def on_save(*_args) -> None:
            buf = guide_tv.get_buffer()
            s, e = buf.get_bounds()
            r = IntentRule(
                id=existing.id if existing else None,
                name=name_e.get_text().strip() or "Custom Rule",
                keywords=kw_e.get_text().strip(),
                priority=prios[p_dd.get_selected()],
                action=actions[a_dd.get_selected()],
                guidance=buf.get_text(s, e, True).strip(),
                enabled=existing.enabled if existing else True,
            )
            self.db.upsert_rule(r)
            dlg.close()
            self._render_rules_list()

        save_btn.connect("clicked", on_save)
        tv.set_content(box)
        dlg.set_child(tv)
        dlg.present(self)

    def open_dtmf_dialog(self) -> None:
        dlg = Adw.Dialog(title="Send DTMF Tone")
        dlg.set_content_width(280)
        dlg.set_content_height(280)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        grid = Gtk.Grid(column_spacing=8, row_spacing=8, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12, column_homogeneous=True)
        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"]
        for idx, k in enumerate(keys):
            btn = Gtk.Button(label=k)
            btn.add_css_class("compact-btn")
            btn.connect("clicked", lambda *_a, d=k: self.controller.send_dtmf(d))
            grid.attach(btn, idx % 3, idx // 3, 1, 1)
        tv.set_content(grid)
        dlg.set_child(tv)
        dlg.present(self)

    def open_simulator_dialog(self) -> None:
        dlg = Adw.Dialog(title="Dry-Run Call Simulator")
        dlg.set_content_width(340)
        dlg.set_content_height(330)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)

        info = Gtk.Label(
            label="Test PineCall safely without dialing cellular. Uses your configured Voice API key, or an offline rule-aware agent if no key is set.",
            xalign=0,
            wrap=True,
        )
        info.add_css_class("dim-label")
        box.append(info)

        caller_e = Gtk.Entry(text="+447700900123", placeholder_text="Simulated caller number")
        box.append(caller_e)

        b_in = Gtk.Button(label="Simulate Incoming Screened Call")
        b_in.add_css_class("suggested-action")
        b_in.add_css_class("compact-btn")
        b_in.connect(
            "clicked",
            lambda *_: (
                self.controller.start_simulated_call(mode="incoming", number=caller_e.get_text().strip(), contact_name="Simulated Caller"),
                dlg.close(),
            ),
        )
        box.append(b_in)

        b_out = Gtk.Button(label="Simulate DHL Parcel Mission")
        b_out.add_css_class("compact-btn")
        b_out.connect(
            "clicked",
            lambda *_: (
                self.controller.start_simulated_call(
                    mode="mission",
                    number="+448442480844",
                    contact_name="DHL Support",
                    mission=Mission(
                        id=None,
                        title="Find out why parcel is held",
                        target_name="DHL Support",
                        target_number="+448442480844",
                        mission_prompt="Ask why the parcel is being held, handle IVR or hold, and get release instructions.",
                        success_criteria="Reason + tracking/release reference",
                    ),
                ),
                dlg.close(),
            ),
        )
        box.append(b_out)

        tv.set_content(box)
        dlg.set_child(tv)
        dlg.present(self)

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._live_timer_id is not None:
            try:
                GLib.source_remove(self._live_timer_id)
            except Exception:
                pass
            self._live_timer_id = None
        self.controller.cleanup()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineCallApp(Adw.Application):
    """Single-instance GTK4/Libadwaita PineCall application."""

    def __init__(self, controller: Optional[CallController] = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self._controller = controller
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
            win = PineCallWindow(self, controller=self._controller)
        win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineCallWindow):
            win.cleanup()
        self.quit()

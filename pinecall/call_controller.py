"""Orchestrates incoming call screening, persistent outbound missions, hold waiting, and simulator."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from gi.repository import GLib

from .audio_bridge import CallAudioStream, RT5640CallBridge, UtteranceSegmenter
from .config import PineCallConfig
from .db import PRIORITY_ORDER, CallLog, ContactsResolver, IntentRule, Mission, PineCallDB, utc_now_iso
from .telephony import CallAudioClient, CallInfo, ModemVoiceClient, send_priority_notification
from .voice_engine import (
    BaseVoiceSession,
    VoiceAgentCallbacks,
    build_call_system_prompt,
    create_voice_session,
    summarize_call_transcript,
)

log = logging.getLogger(__name__)


@dataclass
class ActiveCallContext:
    call_path: str
    mode: str                 # incoming | mission | sim_incoming | sim_mission
    number: str
    contact_name: str = ""
    mission: Optional[Mission] = None
    phase: str = "connecting"  # ringing | connecting | speaking | listening | on_hold | ivr_menu | human_takeover
    priority: str = "normal"
    started_monotonic: float = field(default_factory=time.monotonic)
    started_iso: str = field(default_factory=utc_now_iso)
    hold_started_monotonic: Optional[float] = None
    monitor_audio: bool = False
    voicemail_detected: bool = False
    mission_completed: bool = False
    collected_info: str = ""
    transcript: List[Dict[str, str]] = field(default_factory=list)
    takeover_requested: bool = False
    end_reason: str = ""
    simulated: bool = False


class _OfflineMockSession(BaseVoiceSession):
    """Rule-aware deterministic dry-run session when no Voice API key is configured yet."""

    def __init__(
        self,
        config: PineCallConfig,
        rules: List[IntentRule],
        callbacks: VoiceAgentCallbacks,
        *,
        mode: str,
        mission: Optional[Mission] = None,
    ) -> None:
        super().__init__(config, "", callbacks)
        self.rules = rules
        self.mode = mode
        self.mission = mission
        self._turns = 0

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        if not self.running:
            return
        self._turns += 1
        user_name = self.config.user_name.strip() or "the user"
        assistant = self.config.assistant_name.strip() or "PineCall Assistant"
        low = text.lower()

        if role_note.upper() == "SYSTEM":
            if self.mode == "mission" and self.mission is not None:
                reply = f"Hello, I am {assistant} calling on behalf of {user_name} regarding: {self.mission.title}."
            else:
                reply = self.config.greeting_template.format(user_name=user_name, assistant_name=assistant)
            self._emit_reply(reply)
            return

        if any(tok in low for tok in ("voicemail", "leave a message", "after the tone", "not available")):
            self._emit_reply("Thank you, I will try calling back shortly.")
            if self.callbacks.on_tool_action:
                self.callbacks.on_tool_action("report_voicemail", {"reason": "Voicemail greeting detected"})
                self.callbacks.on_tool_action("end_call", {"reason": "voicemail"})
            return

        if any(tok in low for tok in ("please hold", "hold the line", "transferring you", "wait a moment")):
            if self.callbacks.on_tool_action:
                self.callbacks.on_tool_action("set_call_phase", {"phase": "on_hold", "note": "Placed on hold"})
            return

        if "press 1" in low or "press 2" in low or "for appointments press" in low:
            if self.callbacks.on_tool_action:
                self.callbacks.on_tool_action("set_call_phase", {"phase": "ivr_menu", "note": "Navigating IVR"})
                self.callbacks.on_tool_action("send_dtmf", {"digits": "1"})
            self._emit_reply("Selecting option 1.")
            return

        for r in self.rules:
            if r.enabled and any(kw in low for kw in r.keyword_list()):
                if self.callbacks.on_tool_action:
                    self.callbacks.on_tool_action("mark_priority", {"priority": r.priority, "reason": r.name})
                if r.action == "decline_end":
                    self._emit_reply(f"Thank you, {user_name} is not looking for {r.name.lower()} right now. Goodbye.")
                    if self.callbacks.on_tool_action:
                        self.callbacks.on_tool_action("end_call", {"reason": f"Declined ({r.name})"})
                    return
                if r.priority in ("high", "critical"):
                    self._emit_reply(
                        f"Understood, this is urgent regarding {r.name}. I am notifying {user_name} right away — could you share the tracking or reference number?"
                    )
                    return

        if self.mode == "mission" and self.mission is not None:
            if any(tok in low for tok in ("confirmed", "booked", "reference", "extension", "cleared", "appointment is")):
                self._emit_reply("Thank you very much for confirming those details. Goodbye!")
                if self.callbacks.on_tool_action:
                    self.callbacks.on_tool_action(
                        "complete_mission",
                        {"summary": f"Completed: {text}", "collected_info": text},
                    )
                    self.callbacks.on_tool_action("end_call", {"reason": "Mission complete"})
                return
            self._emit_reply(f"Could you confirm the exact details or reference for: {self.mission.title}?")
            return

        self._emit_reply(
            f"Thank you, I have noted that for {user_name}. Best callback hours are {self.config.preferred_callback_times}."
        )

    def _emit_reply(self, reply: str) -> None:
        if self.callbacks.on_transcript:
            self.callbacks.on_transcript("AI", reply)


class CallController:
    """Central runtime state machine connecting ModemManager, RT5640, Voice API, and SQLite."""

    def __init__(
        self,
        *,
        db: PineCallDB,
        config: PineCallConfig,
        contacts: Optional[ContactsResolver] = None,
        modem: Optional[ModemVoiceClient] = None,
        callaudio: Optional[CallAudioClient] = None,
        bridge: Optional[RT5640CallBridge] = None,
        notifier: Callable[[str, str, str], bool] = send_priority_notification,
        enable_audio_stream: bool = True,
        enable_scheduler: bool = True,
    ) -> None:
        self.db = db
        self.config = config
        self.contacts = contacts or ContactsResolver()
        self.modem = modem or ModemVoiceClient(connect_dbus=True)
        self.callaudio = callaudio or CallAudioClient()
        self.bridge = bridge or RT5640CallBridge()
        self.notifier = notifier
        self.enable_audio_stream = enable_audio_stream

        self._lock = threading.RLock()
        self._active: Optional[ActiveCallContext] = None
        self._voice_session: Optional[BaseVoiceSession] = None
        self._audio_stream: Optional[CallAudioStream] = None
        self._segmenter = UtteranceSegmenter()
        self._ring_timers: Dict[str, int] = {}
        self._scheduler_timer_id: Optional[int] = None
        self._hold_watch_timer_id: Optional[int] = None
        self._cleaned_up = False

        self.on_state_updated: Optional[Callable[[], None]] = None

        self.modem.on_call_added = self._on_modem_call_added
        self.modem.on_call_state_changed = self._on_modem_call_state_changed
        self.modem.on_call_deleted = self._on_modem_call_deleted

        if enable_scheduler:
            self._scheduler_timer_id = GLib.timeout_add_seconds(15, self._on_scheduler_tick)

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        for src_id in list(self._ring_timers.values()):
            try:
                GLib.source_remove(src_id)
            except Exception:
                pass
        self._ring_timers.clear()
        for tid in (self._scheduler_timer_id, self._hold_watch_timer_id):
            if tid is not None:
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
        self._stop_active_media_and_restore()
        self.modem.close()

    def _emit_ui_update(self) -> None:
        cb = self.on_state_updated
        if cb:
            try:
                GLib.idle_add(lambda: (cb(), False)[1])
            except Exception:
                cb()

    def get_active_snapshot(self) -> Optional[ActiveCallContext]:
        with self._lock:
            return self._active

    def update_config(self, new_config: PineCallConfig) -> None:
        with self._lock:
            self.config = new_config

    # ------------------------------------------------------------------
    # Incoming Call Screening
    # ------------------------------------------------------------------
    def _on_modem_call_added(self, info: CallInfo) -> None:
        if info.direction != "incoming" or info.state != "ringing_in":
            return
        with self._lock:
            if self._active is not None or not self.config.screening_enabled:
                return
            contact = self.contacts.lookup(info.number)
            if self.config.screen_unknown_only and contact is not None:
                log.info("Skipping AI screen for known contact %s", contact.get("full_name"))
                return

            delay = max(0, int(self.config.ring_delay_seconds))
            if delay == 0:
                threading.Thread(target=self._answer_and_screen, args=(info,), daemon=True).start()
            else:
                tid = GLib.timeout_add_seconds(delay, self._on_ring_delay_expired, info)
                self._ring_timers[info.path] = tid

    def _on_ring_delay_expired(self, info: CallInfo) -> bool:
        self._ring_timers.pop(info.path, None)
        calls = {c.path: c for c in self.modem.refresh_calls()}
        cur = calls.get(info.path)
        if cur is not None and cur.state == "ringing_in" and self.config.screening_enabled:
            threading.Thread(target=self._answer_and_screen, args=(cur,), daemon=True).start()
        return False

    def _on_modem_call_state_changed(self, info: CallInfo, _old_state: str, reason: str) -> None:
        # Cancel screening timer if human answered or caller hung up early
        if info.state != "ringing_in" and info.path in self._ring_timers:
            tid = self._ring_timers.pop(info.path)
            try:
                GLib.source_remove(tid)
            except Exception:
                pass
            if info.state == "active" and self._active is None:
                log.info("Human answered incoming call %s before AI screen delay", info.number)

        with self._lock:
            act = self._active
            if act is None or act.call_path != info.path:
                return
            if info.state == "active" and act.phase in ("ringing", "connecting"):
                act.phase = "speaking"
                self._start_media_bridge(act)
                if self._voice_session:
                    self._voice_session.trigger_greeting()
                self._emit_ui_update()
            elif info.state == "held":
                act.phase = "on_hold"
                act.hold_started_monotonic = act.hold_started_monotonic or time.monotonic()
                self._emit_ui_update()
            elif info.state == "terminated":
                act.end_reason = reason
                threading.Thread(target=self._finalize_active_call, args=(reason,), daemon=True).start()

    def _on_modem_call_deleted(self, call_path: str) -> None:
        if call_path in self._ring_timers:
            tid = self._ring_timers.pop(call_path)
            try:
                GLib.source_remove(tid)
            except Exception:
                pass
        with self._lock:
            if self._active and self._active.call_path == call_path:
                threading.Thread(target=self._finalize_active_call, args=("terminated",), daemon=True).start()

    def _answer_and_screen(self, info: CallInfo) -> None:
        with self._lock:
            if self._active is not None:
                return
            contact = self.contacts.lookup(info.number)
            cname = (contact or {}).get("full_name", "")
            act = ActiveCallContext(
                call_path=info.path,
                mode="incoming",
                number=info.number,
                contact_name=cname,
                phase="connecting",
                monitor_audio=self.config.monitor_audio_by_default,
            )
            self._active = act

        if not self.modem.accept_call(info.path):
            with self._lock:
                self._active = None
            self._emit_ui_update()
            return

        self.callaudio.select_mode(True)
        self._start_media_bridge(act)
        if self._voice_session:
            self._voice_session.trigger_greeting()
        self._emit_ui_update()

    # ------------------------------------------------------------------
    # Outbound Missions & Retries
    # ------------------------------------------------------------------
    def _on_scheduler_tick(self) -> bool:
        if self._cleaned_up:
            return False
        if not self.db.has_pending_missions():
            return True
        with self._lock:
            if self._active is not None:
                return True
        due = self.db.get_due_missions()
        if due:
            self.start_mission_now(due[0].id)
        return True

    def start_mission_now(self, mission_id: Optional[int]) -> Tuple[bool, str]:
        if mission_id is None:
            return False, "Missing mission ID."
        m = self.db.get_mission(mission_id)
        if m is None:
            return False, "Mission not found."
        with self._lock:
            if self._active is not None:
                return False, "Another call is already active."
            m.status = "active"
            m.attempts += 1
            m.last_attempt_at = utc_now_iso()
            self.db.upsert_mission(m)

            act = ActiveCallContext(
                call_path="",
                mode="mission",
                number=m.target_number,
                contact_name=m.target_name,
                mission=m,
                phase="ringing",
                monitor_audio=self.config.monitor_audio_by_default,
            )
            self._active = act

        call_path = self.modem.create_and_start_call(m.target_number)
        if not call_path:
            self._handle_failed_mission_dial(m, "Modem failed to initiate call")
            with self._lock:
                self._active = None
            self._emit_ui_update()
            return False, "Could not place call (check SIM/Modem)."

        with self._lock:
            if self._active is act:
                act.call_path = call_path
        self.callaudio.select_mode(True)
        self._emit_ui_update()
        return True, f"Dialing {m.target_name or m.target_number}..."

    def _handle_failed_mission_dial(self, m: Mission, reason: str) -> None:
        if m.attempts <= m.max_retries:
            nxt = datetime.now(timezone.utc) + timedelta(minutes=max(1, m.retry_interval_min))
            m.status = "retry_scheduled"
            m.next_retry_at = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
            m.result_summary = f"Attempt {m.attempts} unanswered ({reason}); retrying in {m.retry_interval_min}m."
            self.db.upsert_mission(m)
        else:
            m.status = "failed"
            m.next_retry_at = ""
            m.result_summary = f"Failed after {m.attempts} attempts ({reason})."
            self.db.upsert_mission(m)
            self.notifier(
                f"Mission Unanswered: {m.title}",
                m.result_summary,
                "high",
            )

    # ------------------------------------------------------------------
    # Simulator (Safe Dry-Run Testing Without Cellular Dialing)
    # ------------------------------------------------------------------
    def start_simulated_call(
        self,
        *,
        mode: str,
        number: str,
        contact_name: str = "",
        mission: Optional[Mission] = None,
    ) -> Tuple[bool, str]:
        with self._lock:
            if self._active is not None:
                return False, "End current active call first."
            act = ActiveCallContext(
                call_path="sim://call",
                mode=mode,
                number=number or "+440000000000",
                contact_name=contact_name,
                mission=mission,
                phase="speaking",
                simulated=True,
            )
            self._active = act

        self._setup_voice_session(act)
        if self._voice_session:
            self._voice_session.trigger_greeting()
        self._emit_ui_update()
        return True, "Simulated call started."

    def send_simulated_caller_text(self, text: str) -> None:
        with self._lock:
            act = self._active
            vs = self._voice_session
        if act is None or not text.strip():
            return
        act.transcript.append({"speaker": "Caller", "text": text.strip()})
        # Immediate hold timer reset when live speech arrives
        if act.phase == "on_hold":
            act.phase = "listening"
            act.hold_started_monotonic = None
        if vs is not None:
            vs.send_text_turn(text.strip(), role_note="Caller")
        self._emit_ui_update()

    def end_simulated_call(self) -> None:
        with self._lock:
            if self._active is None or not self._active.simulated:
                return
        self._finalize_active_call("simulated_end")

    # ------------------------------------------------------------------
    # Mid-Call Actions (Whisper, DTMF, Monitor, Take Over, Hangup)
    # ------------------------------------------------------------------
    def inject_whisper(self, instruction: str) -> None:
        with self._lock:
            act = self._active
            vs = self._voice_session
        if act is None or not instruction.strip() or vs is None:
            return
        act.transcript.append({"speaker": "User Whisper", "text": instruction.strip()})
        vs.send_text_turn(instruction.strip(), role_note="USER INSTRUCTION (do not quote verbatim)")
        self._emit_ui_update()

    def send_dtmf(self, digits: str) -> bool:
        with self._lock:
            act = self._active
        if act is None or not digits:
            return False
        act.transcript.append({"speaker": "DTMF", "text": f"Pressed {digits}"})
        self._emit_ui_update()
        if act.simulated:
            return True
        return self.modem.send_dtmf(act.call_path, digits)

    def set_monitor_audio(self, enabled: bool) -> None:
        with self._lock:
            if self._active:
                self._active.monitor_audio = bool(enabled)
            if self._audio_stream:
                self._audio_stream.monitor_audio = bool(enabled)
        self._emit_ui_update()

    def take_over_active_call(self) -> None:
        """Stop AI agent mid-call and hand microphone/earpiece straight back to the human user."""
        with self._lock:
            act = self._active
            if act is None:
                return
            act.phase = "human_takeover"
            act.transcript.append({"speaker": "System", "text": "Human user took over the call."})
        self._stop_active_media_and_restore()
        if not act.simulated:
            self.callaudio.mute_mic(False)
        self._emit_ui_update()

    def hangup_active_call(self) -> None:
        with self._lock:
            act = self._active
        if act is None:
            return
        if act.simulated:
            self.end_simulated_call()
            return
        self.modem.hangup_call(act.call_path)

    # ------------------------------------------------------------------
    # Media & Voice Session Plumbing
    # ------------------------------------------------------------------
    def _setup_voice_session(self, act: ActiveCallContext) -> None:
        rules = self.db.list_rules(enabled_only=True)
        caller_info = self.contacts.lookup(act.number)
        prompt = build_call_system_prompt(
            self.config,
            rules,
            mode="mission" if act.mission else "incoming",
            caller_info=caller_info,
            mission=act.mission,
        )

        callbacks = VoiceAgentCallbacks(
            on_ai_audio=self._on_ai_audio_chunk,
            on_transcript=self._on_voice_transcript,
            on_tool_action=self._on_voice_tool_action,
            on_status=lambda _s: self._emit_ui_update(),
            on_error=self._on_voice_error,
        )

        if act.simulated and not self.config.effective_api_key():
            vs: BaseVoiceSession = _OfflineMockSession(
                self.config,
                rules,
                callbacks,
                mode="mission" if act.mission else "incoming",
                mission=act.mission,
            )
        else:
            vs = create_voice_session(self.config, prompt, callbacks)

        self._voice_session = vs
        vs.start()

    def _start_media_bridge(self, act: ActiveCallContext) -> None:
        self._segmenter.reset()
        self._setup_voice_session(act)
        if not self.enable_audio_stream or act.simulated:
            return
        self.bridge.engage_ai_bridge(mute_room_mic=True)
        stream = CallAudioStream(
            on_rx_pcm=self._on_modem_rx_pcm,
            monitor_audio=act.monitor_audio,
            sample_rate=16000,
        )
        self._audio_stream = stream
        stream.start()
        if act.mission and self._hold_watch_timer_id is None:
            self._hold_watch_timer_id = GLib.timeout_add_seconds(5, self._on_hold_watchdog)

    def _stop_active_media_and_restore(self) -> None:
        if self._voice_session is not None:
            try:
                self._voice_session.stop()
            except Exception:
                pass
            self._voice_session = None
        if self._audio_stream is not None:
            try:
                self._audio_stream.stop()
            except Exception:
                pass
            self._audio_stream = None
        if self.bridge.engaged:
            self.bridge.restore_human_audio()
        if self._hold_watch_timer_id is not None:
            try:
                GLib.source_remove(self._hold_watch_timer_id)
            except Exception:
                pass
            self._hold_watch_timer_id = None

    def _on_modem_rx_pcm(self, mono_16k: bytes) -> None:
        with self._lock:
            act = self._active
            vs = self._voice_session
        if act is None or vs is None:
            return

        utterances, hold_event = self._segmenter.feed_pcm16(mono_16k)
        if hold_event is not None:
            kind, elapsed = hold_event
            if act.phase != "on_hold":
                act.phase = "on_hold"
                act.hold_started_monotonic = time.monotonic()
                act.transcript.append({"speaker": "System", "text": f"On hold ({kind} detected)"})
                self._emit_ui_update()

        # Always stream raw audio for live WebSocket models; feed segmented utterances for REST turn models
        vs.send_rx_pcm(mono_16k)
        for utt in utterances:
            if act.phase == "on_hold":
                act.phase = "listening"
                act.hold_started_monotonic = None
                self._emit_ui_update()
            vs.send_utterance_pcm(utt)

    def _on_ai_audio_chunk(self, mono_16k: bytes) -> None:
        stream = self._audio_stream
        if stream is not None and mono_16k:
            stream.queue_tx_pcm16(mono_16k)

    def _on_voice_transcript(self, speaker: str, text: str) -> None:
        with self._lock:
            act = self._active
            if act is None or not text:
                return
            act.transcript.append({"speaker": speaker, "text": text})
            if speaker.lower() == "caller":
                if act.phase == "on_hold":
                    act.phase = "listening"
                    act.hold_started_monotonic = None
                rules = self.db.list_rules(enabled_only=True)
                for r in rules:
                    if r.enabled and any(kw in text.lower() for kw in r.keyword_list()):
                        if PRIORITY_ORDER.get(r.priority, 1) > PRIORITY_ORDER.get(act.priority, 1):
                            act.priority = r.priority
        self._emit_ui_update()

    def _on_voice_error(self, err: str) -> None:
        with self._lock:
            if self._active:
                self._active.transcript.append({"speaker": "Error", "text": err})
        self._emit_ui_update()

    def _on_voice_tool_action(self, name: str, args: Dict[str, Any]) -> None:
        with self._lock:
            act = self._active
        if act is None:
            return

        if name == "send_dtmf":
            digits = str(args.get("digits", "")).strip()
            self.send_dtmf(digits)
        elif name == "mark_priority":
            prio = str(args.get("priority", "normal")).lower()
            reason = str(args.get("reason", ""))
            if PRIORITY_ORDER.get(prio, 1) >= PRIORITY_ORDER.get(act.priority, 1):
                act.priority = prio
            if prio in ("high", "critical"):
                self.notifier(
                    f"Urgent Call: {act.contact_name or act.number}",
                    reason or "High-priority caller detected.",
                    prio,
                )
        elif name == "set_call_phase":
            phase = str(args.get("phase", "listening"))
            act.phase = phase
            if phase == "on_hold":
                act.hold_started_monotonic = act.hold_started_monotonic or time.monotonic()
            else:
                act.hold_started_monotonic = None
        elif name == "report_voicemail":
            act.voicemail_detected = True
            act.transcript.append({"speaker": "System", "text": f"Voicemail: {args.get('reason', '')}"})
        elif name == "complete_mission":
            act.mission_completed = True
            act.collected_info = str(args.get("collected_info", "")).strip()
            if act.mission:
                act.mission.result_summary = str(args.get("summary", "")).strip()
                act.mission.collected_info = act.collected_info
        elif name == "request_user_takeover":
            act.takeover_requested = True
            act.priority = "critical" if act.priority != "critical" else act.priority
            self.notifier(
                f"Take Over Call: {act.contact_name or act.number}",
                str(args.get("reason", "AI agent requests human takeover.")),
                "critical",
            )
        elif name == "end_call":
            act.end_reason = str(args.get("reason", "completed"))
            if not act.simulated:
                GLib.timeout_add(1600, lambda p=act.call_path: (self.modem.hangup_call(p), False)[1])
            else:
                GLib.timeout_add(300, lambda: (self.end_simulated_call(), False)[1])
        self._emit_ui_update()

    def _on_hold_watchdog(self) -> bool:
        with self._lock:
            act = self._active
        if act is None or self._cleaned_up:
            return False
        if act.mission and act.phase == "on_hold" and act.hold_started_monotonic is not None:
            held_min = (time.monotonic() - act.hold_started_monotonic) / 60.0
            if held_min >= max(1, act.mission.max_hold_min):
                act.end_reason = f"Exceeded max hold limit ({act.mission.max_hold_min}m)"
                self.notifier(
                    f"Hold Timeout: {act.mission.title}",
                    f"Waited {act.mission.max_hold_min}m on hold; scheduling retry.",
                    "high",
                )
                self.hangup_active_call()
                return False
        return True

    def _finalize_active_call(self, end_reason: str) -> None:
        with self._lock:
            act = self._active
            if act is None:
                return
            self._active = None

        self._stop_active_media_and_restore()
        if not act.simulated:
            self.callaudio.select_mode(False)

        duration = max(0, int(round(time.monotonic() - act.started_monotonic)))
        rules = self.db.list_rules(enabled_only=True)
        summary = summarize_call_transcript(
            self.config,
            act.transcript,
            rules,
            mission=act.mission,
            detected_priority=act.priority,
            offline_only=act.simulated and not self.config.effective_api_key(),
        )

        should_notify = (
            PRIORITY_ORDER.get(summary.priority, 1) >= PRIORITY_ORDER.get(self.config.notify_min_priority, 2)
            or act.mission_completed
            or act.takeover_requested
        )

        log_entry = CallLog(
            id=None,
            direction="simulated" if act.simulated else ("outgoing" if act.mission else "incoming"),
            number=act.number,
            contact_name=act.contact_name,
            mission_id=act.mission.id if act.mission else None,
            started_at=act.started_iso,
            ended_at=utc_now_iso(),
            duration_sec=duration,
            status="simulated" if act.simulated else ("human_takeover" if act.phase == "human_takeover" else "completed"),
            priority=summary.priority,
            headline=summary.headline,
            summary=summary.summary,
            action_items=summary.action_items,
            transcript=act.transcript,
            notified=should_notify,
        )
        self.db.save_call_log(log_entry)

        if act.mission is not None and not act.simulated:
            m = act.mission
            if act.mission_completed:
                m.status = "completed"
                m.next_retry_at = ""
                if not m.result_summary:
                    m.result_summary = summary.summary
                self.db.upsert_mission(m)
            elif act.takeover_requested:
                m.status = "needs_user"
                m.result_summary = summary.summary
                self.db.upsert_mission(m)
            elif act.voicemail_detected or end_reason in ("refused_or_busy", "error", "unknown", "terminated"):
                self._handle_failed_mission_dial(
                    m,
                    "voicemail" if act.voicemail_detected else (end_reason or "not answered"),
                )
            else:
                m.status = "completed"
                m.result_summary = summary.summary
                self.db.upsert_mission(m)

        if should_notify:
            self.notifier(
                f"{summary.priority.upper()}: {summary.headline}",
                f"{act.contact_name or act.number}: {summary.summary[:180]}",
                summary.priority,
            )
        self._emit_ui_update()

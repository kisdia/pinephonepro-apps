"""Unit and headless Wayland GTK4 integration tests for PineCall."""

from __future__ import annotations

import array
import json
import math
import os
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from unittest import mock

from pinecall.audio_bridge import RT5640CallBridge, UtteranceSegmenter, pcm16_to_wav_bytes, resample_pcm16
from pinecall.call_controller import CallController
from pinecall.config import PineCallConfig, detect_pineide_gemini_key, provider_default_model
from pinecall.db import CallLog, ContactsResolver, IntentRule, Mission, PineCallDB
from pinecall.telephony import CallInfo
from pinecall.voice_engine import (
    GeminiNeonInteractionsSession,
    VoiceAgentCallbacks,
    build_call_system_prompt,
    create_voice_session,
    summarize_call_transcript,
)


class _FakeModem:
    def __init__(self) -> None:
        self.on_call_added = None
        self.on_call_state_changed = None
        self.on_call_deleted = None
        self.calls = {}
        self.accepted = []
        self.hung_up = []
        self.dtmf_sent = []
        self.dialed = []
        self.fail_dial = False

    def close(self) -> None:
        pass

    def refresh_calls(self):
        return list(self.calls.values())

    def get_modem_summary(self):
        return True, "Modem 0 (connected, lte)"

    def accept_call(self, path: str) -> bool:
        self.accepted.append(path)
        if path in self.calls:
            self.calls[path].state = "active"
        return True

    def hangup_call(self, path: str) -> bool:
        self.hung_up.append(path)
        if path in self.calls:
            self.calls[path].state = "terminated"
        return True

    def send_dtmf(self, path: str, digits: str) -> bool:
        self.dtmf_sent.append((path, digits))
        return True

    def create_and_start_call(self, number: str):
        self.dialed.append(number)
        if self.fail_dial:
            return None
        path = f"/org/freedesktop/ModemManager1/Call/{len(self.dialed)}"
        self.calls[path] = CallInfo(path=path, number=number, direction="outgoing", state="dialing")
        return path


class _FakeCallAudio:
    def __init__(self) -> None:
        self.modes = []
        self.mutes = []

    def select_mode(self, call_mode: bool) -> bool:
        self.modes.append(call_mode)
        return True

    def mute_mic(self, muted: bool) -> bool:
        self.mutes.append(muted)
        return True


class PineCallCoreTests(unittest.TestCase):
    def test_config_0600_and_pineide_key_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_p = root / "pinecall" / "config.json"
            ide_dir = root / "pineide"
            ide_dir.mkdir(parents=True)
            (ide_dir / "config.json").write_text('{"api_key": "test-gem-key-123"}\n', encoding="utf-8")

            self.assertEqual(detect_pineide_gemini_key(config_home=root), "test-gem-key-123")
            cfg = PineCallConfig(api_key="secret-voice-key", user_name="Alex", ring_delay_seconds=10)
            cfg.save(cfg_p)

            mode = stat.S_IMODE(cfg_p.stat().st_mode)
            self.assertEqual(mode, 0o600)
            loaded = PineCallConfig.load(cfg_p)
            self.assertEqual(loaded.api_key, "secret-voice-key")
            self.assertEqual(loaded.user_name, "Alex")

    def test_db_rules_missions_and_pinecontacts_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = PineCallDB(root / "pinecall.db")

            rules = db.list_rules()
            self.assertGreaterEqual(len(rules), 4)
            dhl = db.match_intent_rules("Hello this is DHL Express about your parcel")
            self.assertEqual(dhl[0].priority, "high")
            estate = db.match_intent_rules("We are an estate agent calling about property valuation")
            self.assertEqual(estate[0].action, "decline_end")

            contacts_file = root / "contacts.json"
            contacts_file.write_text(
                json.dumps(
                    {
                        "contacts": [
                            {
                                "full_name": "DHL Depot Manager",
                                "company": "DHL",
                                "phone": "07700 900456",
                                "notes": "Gate code 1234",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            resolver = ContactsResolver(contacts_file)
            hit = resolver.lookup("+447700900456")
            self.assertIsNotNone(hit)
            self.assertEqual(hit["full_name"], "DHL Depot Manager")
            self.assertEqual(len(resolver.list_callable_contacts()), 1)

            mid = db.upsert_mission(
                Mission(
                    id=None,
                    title="Book Haircut",
                    target_name="Salon",
                    target_number="07700900999",
                    mission_prompt="Book haircut Friday 17:30",
                    status="retry_scheduled",
                    next_retry_at="2020-01-01T00:00:00Z",
                )
            )
            due = db.get_due_missions(now_iso="2026-12-05T03:00:00Z")
            self.assertEqual([m.id for m in due], [mid])

    def test_rt5640_bridge_amixer_routing_and_restore(self) -> None:
        calls = []

        def fake_runner(cmd, _timeout=4.0):
            calls.append(list(cmd))
            if "cget" in cmd:
                return 0, "name='DAC MIXL INF1 Switch' values=off", ""
            return 0, "", ""

        bridge = RT5640CallBridge(card="0", runner=fake_runner)
        ok_probe, _ = bridge.probe_controls()
        self.assertTrue(ok_probe)
        self.assertTrue(bridge.engage_ai_bridge(mute_room_mic=True))
        self.assertTrue(bridge.engaged)
        self.assertTrue(bridge.restore_human_audio())
        self.assertFalse(bridge.engaged)

        joined = "\n".join(" ".join(c) for c in calls)
        self.assertIn("name='Stereo ADC MIXR ADC1 Switch' on", joined)
        self.assertIn("name='DAC MIXL Stereo ADC Switch' off", joined)
        self.assertIn("name='DAC MIXL INF1 Switch' on", joined)
        self.assertIn("name='DAC MIXL INF1 Switch' off", joined)
        self.assertIn("name='DAC MIXL Stereo ADC Switch' on", joined)
        self.assertIn("name='Stereo ADC MIXR ADC1 Switch' off", joined)

    def test_utterance_segmenter_speech_hold_and_resample(self) -> None:
        tone_16k = array.array(
            "h",
            (int(math.sin(i * 0.25) * 5000) for i in range(1600)),
        ).tobytes()
        tone_24k = resample_pcm16(tone_16k, 16000, 24000)
        self.assertGreater(len(tone_24k), len(tone_16k))
        wav = pcm16_to_wav_bytes(tone_16k, 16000)
        self.assertTrue(wav.startswith(b"RIFF"))

        seg = UtteranceSegmenter(
            speech_threshold=300.0,
            silence_end_ms=200,
            min_speech_ms=100,
            silence_hold_sec=0.5,
            continuous_hold_sec=0.4,
        )
        speech_chunk = array.array("h", [2000] * 3200).tobytes()  # 200 ms @ 16 kHz
        sil_200 = b"\x00" * (3200 * 2)

        utts, hold = seg.feed_pcm16(speech_chunk)
        self.assertEqual(utts, [])
        self.assertIsNone(hold)
        utts, hold = seg.feed_pcm16(sil_200)
        self.assertEqual(len(utts), 1)
        self.assertIsNone(hold)

        # Continuous hold music detection (> 0.4s)
        seg.reset()
        events = []
        for _ in range(3):
            _, h = seg.feed_pcm16(speech_chunk)
            if h:
                events.append(h)
        self.assertTrue(any(kind == "continuous_audio" for kind, _ in events))

        # Extended silence hold (> 0.5s)
        seg.reset()
        sevents = []
        for _ in range(4):
            _, h = seg.feed_pcm16(sil_200)
            if h:
                sevents.append(h)
        self.assertTrue(any(kind == "silence" for kind, _ in sevents))

    def test_controller_screening_simulation_mission_retry_and_takeover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = PineCallDB(root / "pinecall.db")
            cfg = PineCallConfig(
                user_name="Alex",
                screening_enabled=True,
                ring_delay_seconds=10,
                notify_min_priority="high",
            )
            modem = _FakeModem()
            ca = _FakeCallAudio()
            notes = []

            def fake_notify(title: str, body: str, prio: str) -> bool:
                notes.append((title, body, prio))
                return True

            ctl = CallController(
                db=db,
                config=cfg,
                contacts=ContactsResolver(root / "missing.json"),
                modem=modem,
                callaudio=ca,
                notifier=fake_notify,
                enable_audio_stream=False,
                enable_scheduler=False,
            )

            # 1. Human answers incoming call before ring delay -> AI timer must cancel!
            call_path = "/org/freedesktop/ModemManager1/Call/10"
            in_call = CallInfo(path=call_path, number="+447700900111", direction="incoming", state="ringing_in")
            modem.calls[call_path] = in_call
            ctl._on_modem_call_added(in_call)
            self.assertIn(call_path, ctl._ring_timers)
            in_call.state = "active"
            ctl._on_modem_call_state_changed(in_call, "ringing_in", "accepted")
            self.assertNotIn(call_path, ctl._ring_timers)
            self.assertEqual(modem.accepted, [])

            # 2. Outbound dial failure schedules persistent retry
            mid = db.upsert_mission(
                Mission(
                    id=None,
                    title="Find Held Parcel",
                    target_name="DHL",
                    target_number="+448442480844",
                    mission_prompt="Ask why parcel is held",
                    max_retries=3,
                    retry_interval_min=5,
                )
            )
            modem.fail_dial = True
            ok_dial, _ = ctl.start_mission_now(mid)
            self.assertFalse(ok_dial)
            m_after = db.get_mission(mid)
            self.assertEqual(m_after.status, "retry_scheduled")
            self.assertEqual(m_after.attempts, 1)

            # 3. Simulated incoming DHL call triggers high priority notification & saves summary
            ok_sim, _ = ctl.start_simulated_call(mode="incoming", number="+4412345678", contact_name="DHL")
            self.assertTrue(ok_sim)
            ctl.send_simulated_caller_text("Hi, calling from DHL Express, your parcel #9988 needs customs info.")
            act = ctl.get_active_snapshot()
            self.assertIsNotNone(act)
            self.assertEqual(act.priority, "high")
            ctl.end_simulated_call()
            self.assertIsNone(ctl.get_active_snapshot())
            self.assertTrue(any(p in ("high", "critical") for _, _, p in notes))
            logs = db.list_call_logs()
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0].priority, "high")

            # 4. Simulated outbound mission supports hold phase, DTMF, whisper & human takeover
            modem.fail_dial = False
            ok_m, _ = ctl.start_simulated_call(mode="mission", number="+448442480844", mission=m_after)
            self.assertTrue(ok_m)
            ctl.send_simulated_caller_text("Please hold while we connect you to an agent.")
            self.assertEqual(ctl.get_active_snapshot().phase, "on_hold")
            ctl.send_dtmf("1")
            ctl.inject_whisper("Ask for tracking number")
            ctl.take_over_active_call()
            self.assertEqual(ctl.get_active_snapshot().phase, "human_takeover")
            ctl.end_simulated_call()
            ctl.cleanup()

    def test_prompt_and_offline_summarizer(self) -> None:
        cfg = PineCallConfig(user_name="Sam", background_knowledge="Never give card numbers.")
        db_rules = [
            IntentRule(id=1, name="Hospital", keywords="hospital, doctor", priority="critical", action="notify_urgent")
        ]
        mission = Mission(id=1, title="Clinic Booking", target_name="City Hospital", target_number="01234", mission_prompt="Book checkup")
        prompt = build_call_system_prompt(cfg, db_rules, mode="mission", mission=mission)
        self.assertIn("Sam", prompt)
        self.assertIn("Clinic Booking", prompt)
        self.assertIn("on_hold", prompt)

        summ = summarize_call_transcript(
            cfg,
            [{"speaker": "Caller", "text": "This is City Hospital calling about your appointment."}],
            db_rules,
            offline_only=True,
        )
        self.assertEqual(summ.priority, "critical")

    def test_gemini_neon_interactions_voice_session_and_tools(self) -> None:
        self.assertEqual(provider_default_model("gemini_neon"), "gemini-4-neon")
        cfg = PineCallConfig(provider="gemini_neon", model="gemini-4-neon", api_key="dummy-neon-key")
        transcripts = []
        tools_called = []

        cb = VoiceAgentCallbacks(
            on_transcript=lambda sp, txt: transcripts.append((sp, txt)),
            on_tool_action=lambda fn, args: tools_called.append((fn, args)),
        )
        sess = create_voice_session(cfg, "System instructions", cb)
        self.assertIsInstance(sess, GeminiNeonInteractionsSession)

        recorded_calls = []

        class _Step:
            def __init__(self, stype, *, sid="", name="", arguments=None, content=None):
                self.type = stype
                self.id = sid
                self.name = name
                self.arguments = arguments
                self.content = content or []

        class _Blk:
            def __init__(self, text):
                self.type = "text"
                self.text = text

        class _Inter:
            def __init__(self, iid, steps, output_text=None):
                self.id = iid
                self.steps = steps
                self.output_text = output_text

        fake_seq = [
            _Inter(
                "ncall-1",
                [_Step("function_call", sid="tc-1", name="mark_priority", arguments={"priority": "high", "reason": "DHL"})],
            ),
            _Inter(
                "ncall-2",
                [_Step("model_output", content=[_Blk("Understood, flagging your DHL delivery urgently.")])],
                output_text="Understood, flagging your DHL delivery urgently.",
            ),
        ]

        class _Client:
            class _Ix:
                @staticmethod
                def create(**kwargs):
                    recorded_calls.append(kwargs)
                    return fake_seq.pop(0)

            interactions = _Ix()

        with mock.patch("pinecall.voice_engine._tts_pcm16", return_value=b"\x01\x00" * 160):
            sess.running = True
            sess._run_interaction_turn(_Client(), "[Caller]: This is DHL about your parcel.")

        self.assertEqual(sess._interaction_id, "ncall-2")
        self.assertEqual(recorded_calls[0]["model"], "gemini-4-neon")
        self.assertEqual(recorded_calls[1]["previous_interaction_id"], "ncall-1")
        self.assertEqual(recorded_calls[1]["input"][0]["type"], "function_result")
        self.assertEqual(tools_called, [("mark_priority", {"priority": "high", "reason": "DHL"})])
        self.assertEqual(transcripts, [("AI", "Understood, flagging your DHL delivery urgently.")])


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 UI integration test")
class PineCallHeadlessUITests(unittest.TestCase):
    def test_ui_all_tabs_width_simulator_and_dialogs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.environ["PINECALL_REPO"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pinecall.config import PineCallConfig
from pinecall.db import ContactsResolver, PineCallDB
from pinecall.call_controller import CallController
from pinecall.ui import PineCallApp

tmp = Path(os.environ["HOME"])
cfg = PineCallConfig(user_name="Alex", screening_enabled=True)
cfg.save(tmp / ".config" / "pinecall" / "config.json")
db = PineCallDB(tmp / ".local" / "share" / "pinecall" / "pinecall.db")

class FakeMM:
    on_call_added = None
    on_call_state_changed = None
    on_call_deleted = None
    def close(self): pass
    def refresh_calls(self): return []
    def get_modem_summary(self): return True, "Modem 0 ok"

ctl = CallController(
    db=db, config=cfg, contacts=ContactsResolver(tmp / "contacts.json"),
    modem=FakeMM(), notifier=lambda *a: True, enable_audio_stream=False, enable_scheduler=False
)

class TestApp(PineCallApp):
    def __init__(self):
        super().__init__(controller=ctl)
        self.set_application_id("org.pinephone.PineCall.UITest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        step = {"n": 0}

        def tick():
            n = step["n"]
            step["n"] += 1
            if n == 0:
                min_w, _, _, _ = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                assert min_w <= 360, f"Window min width exceeded 360px: {min_w}"
                for tab in ("calls", "missions", "rules", "settings"):
                    win.view_stack.set_visible_child_name(tab)
                    cw, _, _, _ = win.view_stack.get_child_by_name(tab).measure(Gtk.Orientation.HORIZONTAL, -1)
                    assert cw <= 360, f"Tab {tab} min width exceeded 360px: {cw}"
                win.open_new_mission_dialog()
                return True
            if n == 1:
                dlg = win.get_visible_dialog()
                if dlg is not None:
                    dlg.close()
                win.controller.start_simulated_call(mode="incoming", number="+447700900123", contact_name="DHL Test")
                win.controller.send_simulated_caller_text("Hello, this is DHL Express with your parcel tracking number.")
                return True
            if n == 2:
                assert win.live_banner.get_visible()
                win.controller.end_simulated_call()
                assert len(db.list_call_logs()) == 1
                print("PINECALL_UI_OK", flush=True)
                self.quit_cleanly()
                return False
            self.quit_cleanly()
            return False

        GLib.timeout_add(160, tick)
        GLib.timeout_add(10000, lambda: (print("UI_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

sys.exit(TestApp().run([]))
"""
            env = dict(os.environ)
            env["HOME"] = tmp_home
            env["XDG_CONFIG_HOME"] = str(Path(tmp_home) / ".config")
            env["XDG_DATA_HOME"] = str(Path(tmp_home) / ".local" / "share")
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            repo_dir = str(Path(__file__).resolve().parents[2])
            user_site = site.getusersitepackages()
            env["PINECALL_REPO"] = repo_dir
            env["PYTHONPATH"] = f"{repo_dir}:{user_site}"

            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                sp = tf.name
            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {sp}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                )
            finally:
                try:
                    os.unlink(sp)
                except OSError:
                    pass

            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertEqual(proc.returncode, 0, f"PineCall UI test failed:\n{combined}")
            self.assertIn("PINECALL_UI_OK", combined)
            self.assertNotIn("Broken accounting of active state", combined)
            self.assertNotIn("Failed to set text", combined)
            self.assertNotIn("UI_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

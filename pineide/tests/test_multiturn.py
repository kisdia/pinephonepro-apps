"""Multi-turn session & GTK4 UI regression tests for PineIDE."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pineide.config import (
    AVAILABLE_MODELS,
    clear_conversation,
    get_conversation_file,
    load_conversation,
    sanitize_history,
    save_conversation,
)
from pineide.gemini_client import GeminiSession, uses_interactions_api
from pineide.sudo_manager import SudoSession


class GeminiSessionMultiTurnTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sess = GeminiSession(SudoSession())

    def test_multiturn_with_tools_voice_image_and_error_recovery(self) -> None:
        payloads: list[list[dict]] = []

        responses = [
            # Turn 1 round 1: function call
            {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"functionCall": {"name": "list_files", "args": {"path": "."}}}],
                        }
                    }
                ]
            },
            # Turn 1 round 2: final answer
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Turn 1 OK"}]}}]},
            # Turn 2: simulated transient failure
            RuntimeError("Gemini API HTTP 503: temporary overload"),
            # Turn 3: voice + photo follow-up after failed turn 2
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Turn 3 OK"}]}}]},
        ]

        def fake_post(_api_key: str, _model: str, payload: dict) -> dict:
            payloads.append(payload["contents"])
            nxt = responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        with mock.patch.object(self.sess, "_post_generate", side_effect=fake_post):
            with tempfile.TemporaryDirectory() as ws:
                r1 = self.sess.send_turn(
                    api_key="dummy-key",
                    model="gemini-flash-latest",
                    workspace=ws,
                    user_parts=self.sess.build_user_parts(prompt_text="List workspace"),
                )
                self.assertEqual(r1.text, "Turn 1 OK")
                self.assertEqual(len(self.sess.history), 2)

                with self.assertRaises(RuntimeError):
                    self.sess.send_turn(
                        api_key="dummy-key",
                        model="gemini-flash-latest",
                        workspace=ws,
                        user_parts=self.sess.build_user_parts(prompt_text="Broken turn"),
                    )
                # Failed turn must not corrupt history
                self.assertEqual(len(self.sess.history), 2)

                r3 = self.sess.send_turn(
                    api_key="dummy-key",
                    model="gemini-flash-latest",
                    workspace=ws,
                    user_parts=self.sess.build_user_parts(
                        images_jpeg=[b"\xff\xd8\xff\xd9"],
                        audio_wav=b"RIFF1234WAVEfmt ",
                    ),
                )
                self.assertEqual(r3.text, "Turn 3 OK")
                self.assertEqual(len(self.sess.history), 4)
                self.assertEqual([h["role"] for h in self.sess.history], ["user", "model", "user", "model"])
                # Stripped archived media leaves lightweight text markers instead of raw bytes
                archived_t3 = self.sess.history[2]["parts"]
                self.assertTrue(all("inline_data" not in p for p in archived_t3))

        # Deep-copy isolation: mutating sent payload does not mutate self.history
        payloads[0][0]["parts"].append({"text": "mutated"})
        self.assertEqual(len(self.sess.history[0]["parts"]), 1)

    def test_history_cap_always_starts_with_user(self) -> None:
        with mock.patch.object(
            self.sess,
            "_post_generate",
            return_value={"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]},
        ):
            for i in range(12):
                self.sess.send_turn(
                    api_key="dummy-key",
                    model="gemini-flash-latest",
                    workspace="/home/mobian",
                    user_parts=[{"text": f"msg {i}"}],
                )
        self.assertLessEqual(len(self.sess.history), 20)
        self.assertEqual(self.sess.history[0]["role"], "user")

    def test_conversation_persistence_sanitize_and_clear(self) -> None:
        old = os.environ.get("PINEIDE_CONFIG_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PINEIDE_CONFIG_DIR"] = tmp
            try:
                msgs = [
                    {"role": "user", "text": "Hello", "badges": ["Voice 1.2s"], "tool_logs": []},
                    {"role": "model", "text": "Hi there!", "badges": [], "tool_logs": ["list_files(.) -> 3 items"]},
                ]
                hist = [
                    {"role": "model", "parts": [{"text": "stale orphan model"}]},
                    {"role": "user", "parts": [{"text": "Hello"}, {"inline_data": {"mime_type": "image/jpeg", "data": "abc"}}]},
                    {"role": "model", "parts": [{"text": "Hi there!"}]},
                ]
                save_conversation(msgs, hist)
                conv_path = get_conversation_file()
                self.assertTrue(conv_path.is_file())
                self.assertEqual(stat.S_IMODE(conv_path.stat().st_mode), 0o600)

                loaded_msgs, loaded_hist = load_conversation()
                self.assertEqual(loaded_msgs, msgs)
                # Leading model turn stripped & inline_data omitted
                self.assertEqual(loaded_hist, [
                    {"role": "user", "parts": [{"text": "Hello"}]},
                    {"role": "model", "parts": [{"text": "Hi there!"}]},
                ])

                sess2 = GeminiSession(SudoSession())
                sess2.load_history(loaded_hist)
                self.assertEqual(sess2.get_history_snapshot(), loaded_hist)
                self.assertEqual(sanitize_history([{"role": "model", "parts": [{"text": "only model"}]}]), [])

                # Corrupt file fails safely
                conv_path.write_text("{not valid json", encoding="utf-8")
                self.assertEqual(load_conversation(), ([], []))

                save_conversation(msgs, loaded_hist)
                self.assertTrue(conv_path.is_file())
                clear_conversation()
                self.assertFalse(conv_path.exists())
                self.assertEqual(load_conversation(), ([], []))
            finally:
                if old is None:
                    os.environ.pop("PINEIDE_CONFIG_DIR", None)
                else:
                    os.environ["PINEIDE_CONFIG_DIR"] = old

    def test_gemini_4_neon_interactions_api_tool_loop_and_chaining(self) -> None:
        self.assertIn(("gemini-4-neon", "4 Neon"), AVAILABLE_MODELS)
        self.assertTrue(uses_interactions_api("gemini-4-neon"))
        self.assertFalse(uses_interactions_api("gemini-3.5-flash-lite"))

        calls: list[dict] = []

        class _Step:
            def __init__(self, stype, *, sid="", name="", arguments=None, content=None, text=None):
                self.type = stype
                self.id = sid
                self.name = name
                self.arguments = arguments
                self.content = content or []
                self.text = text

        class _TextBlk:
            def __init__(self, text):
                self.type = "text"
                self.text = text

        class _Interaction:
            def __init__(self, iid, steps, output_text=None):
                self.id = iid
                self.steps = steps
                self.output_text = output_text

        fake_responses = [
            # Turn 1 round 1: function_call to list_files
            _Interaction(
                "int-1a",
                [_Step("function_call", sid="call-1", name="list_files", arguments={"path": "."})],
            ),
            # Turn 1 round 2: final text output
            _Interaction(
                "int-1b",
                [_Step("model_output", content=[_TextBlk("Workspace scanned via Neon.")])],
                output_text="Workspace scanned via Neon.",
            ),
            # Turn 2: multimodal follow-up chaining previous_interaction_id="int-1b"
            _Interaction(
                "int-2",
                [_Step("model_output", content=[_TextBlk("Audio & photo analyzed.")])],
                output_text="Audio & photo analyzed.",
            ),
        ]

        class _FakeClient:
            class _Interactions:
                @staticmethod
                def create(**kwargs):
                    calls.append(kwargs)
                    return fake_responses.pop(0)

            interactions = _Interactions()

        with mock.patch.object(self.sess, "_create_genai_client", return_value=_FakeClient()):
            with tempfile.TemporaryDirectory() as ws:
                r1 = self.sess.send_turn(
                    api_key="dummy-neon-key",
                    model="gemini-4-neon",
                    workspace=ws,
                    user_parts=self.sess.build_user_parts(prompt_text="Inspect workspace"),
                )
                self.assertEqual(r1.text, "Workspace scanned via Neon.")
                self.assertTrue(any("list_files" in tl for tl in r1.tool_logs))
                self.assertEqual(self.sess.last_interaction_id, "int-1b")
                self.assertNotIn("previous_interaction_id", calls[0])
                self.assertEqual(calls[1].get("previous_interaction_id"), "int-1a")
                self.assertEqual(calls[1]["input"][0]["type"], "function_result")
                self.assertEqual(calls[1]["input"][0]["call_id"], "call-1")

                r2 = self.sess.send_turn(
                    api_key="dummy-neon-key",
                    model="gemini-4-neon",
                    workspace=ws,
                    user_parts=self.sess.build_user_parts(
                        prompt_text="Check photo and voice",
                        images_jpeg=[b"\xff\xd8\xff\xd9"],
                        audio_wav=b"RIFF0000WAVE",
                    ),
                )
                self.assertEqual(r2.text, "Audio & photo analyzed.")
                self.assertEqual(calls[2].get("previous_interaction_id"), "int-1b")
                types_sent = [item["type"] for item in calls[2]["input"]]
                self.assertEqual(types_sent, ["text", "image", "audio"])
                self.assertEqual(self.sess.last_interaction_id, "int-2")

                self.sess.clear()
                self.assertIsNone(self.sess.last_interaction_id)


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 integration test")
class PineIDEHeadlessMultiTurnUITests(unittest.TestCase):
    def test_four_consecutive_turns_settings_and_no_gtk_warnings(self) -> None:
        script = """
import os, sys, time
sys.path.insert(0, os.environ["PINEIDE_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk
from pineide.ui import PineIDEApp
from pineide.gemini_client import AgentResult

class MultiTurnTestApp(PineIDEApp):
    def __init__(self):
        super().__init__()
        self.set_application_id("org.pinephone.PineIDE.MultiTurnTest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        win.config["api_key"] = "test-key"
        # Mock load_config so win._send_multimodal_turn sees test api_key without touching user config
        import pineide.ui as ui_mod
        ui_mod.load_config = lambda: {
            "api_key": "test-key",
            "model": "gemini-flash-latest",
            "workspace": "/home/mobian",
            "confirm_sudo": True,
            "voice_auto_send": True,
            "include_open_file": False,
        }
        # Mock recorder so PTT stop runs asynchronously without hardware mic contention
        class _FakeRecorder:
            is_recording = True
            def start(self): return True
            def elapsed_seconds(self): return 0.6
            def stop(self):
                time.sleep(0.05)
                return (b"RIFF0000WAVE" + bytes(64), 0.6)
            def close(self): pass

        win.recorder = _FakeRecorder()

        # Verify our removed CAPTURE EventControllerLegacy controllers/handlers are gone
        def _count_legacy(w):
            c = 0
            obs = w.observe_controllers()
            for i in range(obs.get_n_items()):
                if isinstance(obs.get_item(i), Gtk.EventControllerLegacy):
                    c += 1
            return c
        assert not hasattr(win, "_on_window_ptt_release"), "_on_window_ptt_release should be removed"
        assert not hasattr(win, "_on_ptt_widget_event"), "_on_ptt_widget_event should be removed"
        assert _count_legacy(win.ptt_btn) == 0, "ptt_btn still has EventControllerLegacy!"

        turn_calls = []
        focus_violations = []

        def check_focus_not_in_chat():
            foc = win.get_focus()
            if foc is not None and foc.is_ancestor(win.chat_box):
                focus_violations.append(type(foc).__name__)

        def fake_send(**kw):
            idx = len(turn_calls) + 1
            turn_calls.append(idx)
            if kw.get("on_tool_step"):
                kw["on_tool_step"](f"step {idx}")
            if idx == 1 and kw.get("on_confirm_sudo"):
                def approve():
                    dlg = win.get_visible_dialog()
                    if dlg is None:
                        return True
                    dlg.emit("response", "allow")
                    dlg.close()
                    return False
                GLib.timeout_add(60, approve)
                ok = kw["on_confirm_sudo"]("echo test")
                assert ok is True
            time.sleep(0.04)
            return AgentResult(text=f"Assistant reply {idx}", tool_logs=[f"cmd {idx} -> ok"])

        win.gemini.send_turn = fake_send

        state = {"step": 0}

        def advance():
            if win._busy or win._send_pending or win._ptt_stopping:
                check_focus_not_in_chat()
                return True
            check_focus_not_in_chat()
            s = state["step"]
            if s == 0:
                print("TURN1_ACTIVATE", flush=True)
                win.prompt_entry.grab_focus()
                win.prompt_entry.set_text("First message")
                win.prompt_entry.emit("activate")
                GLib.idle_add(lambda: (check_focus_not_in_chat(), False)[1])
                state["step"] = 1
                return True
            if s == 1:
                print("TURN2_ACTIVATE", flush=True)
                win.prompt_entry.grab_focus()
                win.prompt_entry.set_text("Second message")
                win.prompt_entry.emit("activate")
                GLib.idle_add(lambda: (check_focus_not_in_chat(), False)[1])
                state["step"] = 2
                return True
            if s == 2:
                print("TURN3_SEND_BTN", flush=True)
                win.prompt_entry.grab_focus()
                win.prompt_entry.set_text("Third message")
                win.send_btn.emit("clicked")
                GLib.idle_add(lambda: (check_focus_not_in_chat(), False)[1])
                state["step"] = 3
                return True
            if s == 3:
                print("TURN4_PTT", flush=True)
                win._start_ptt_recording()
                GLib.timeout_add(100, lambda: (win._stop_ptt_recording(), False)[1])
                state["step"] = 4
                return True
            if s == 4:
                print("OPEN_SETTINGS", flush=True)
                win.open_settings_dialog()
                GLib.timeout_add(120, close_settings_and_finish)
                state["step"] = 5
                return False
            return False

        def close_settings_and_finish():
            try:
                dlg = win.get_visible_dialog()
                if dlg is not None:
                    dlg.close()
                assert len(turn_calls) == 4, f"Expected 4 turns, got {turn_calls}"
                assert not focus_violations, f"Focus leaked to chat_box: {focus_violations}"
                print("ALL_4_TURNS_OK", flush=True)
            finally:
                self.quit_cleanly()
            return False

        GLib.timeout_add(250, advance)
        GLib.timeout_add(15000, lambda: (print("TEST_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

app = MultiTurnTestApp()
sys.exit(app.run([]))
"""
        env = dict(os.environ)
        env["WLR_BACKENDS"] = "headless"
        env["WLR_LIBINPUT_NO_DEVICES"] = "1"
        env["PINEIDE_ROOT"] = str(Path(__file__).resolve().parents[1])

        with tempfile.TemporaryDirectory() as cfg_tmp:
            env["PINEIDE_CONFIG_DIR"] = cfg_tmp
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                script_path = tf.name

            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {script_path}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                )
            finally:
                try:
                    os.unlink(script_path)
                except OSError:
                    pass

        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, f"phoc test failed:\n{combined}")
        self.assertIn("ALL_4_TURNS_OK", combined)
        self.assertNotIn("Broken accounting of active state", combined)
        self.assertNotIn("Failed to set text", combined)
        self.assertNotIn("TEST_TIMEOUT", combined)

    def test_autosave_restore_across_relaunch_and_explicit_clear(self) -> None:
        script = """
import os, sys, time, traceback
sys.path.insert(0, os.environ["PINEIDE_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib
from pineide.config import get_conversation_file, load_conversation, save_config
from pineide.ui import PineIDEApp, PineIDEWindow

save_config({"api_key": "test-key", "model": "gemini-flash-latest", "workspace": "/home/mobian", "include_open_file": False})

class PersistTestApp(PineIDEApp):
    def __init__(self):
        super().__init__()
        self.set_application_id("org.pinephone.PineIDE.PersistTest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        mid_checked = {"ok": False}

        def fake_post(_api_key, _model, payload):
            # Question must already be persisted on disk while Gemini request is in-flight
            msgs_mid, _ = load_conversation()
            assert len(msgs_mid) == 1 and msgs_mid[0]["text"] == "Question one", f"Question not autosaved: {msgs_mid}"
            mid_checked["ok"] = True
            time.sleep(0.05)
            turn_n = len([c for c in payload["contents"] if c.get("role") == "user"])
            return {"candidates": [{"content": {"role": "model", "parts": [{"text": f"Saved answer {turn_n}"}]}}]}

        win.gemini._post_generate = fake_post
        win.prompt_entry.set_text("Question one")
        win.send_btn.emit("clicked")

        def check_after_answer():
            try:
                if win._send_pending or win._busy or not mid_checked["ok"]:
                    return True
                msgs, hist = load_conversation()
                assert len(msgs) == 2, f"Expected Q+A saved, got {msgs}"
                assert msgs[1]["text"] == "Saved answer 1"
                assert len(hist) == 2

                # Close first window cleanly and simulate relaunch via fresh PineIDEWindow
                win.close()
                win2 = PineIDEWindow(self)
                win2.present()
                assert len(win2._chat_messages) == 2, f"Restored messages mismatch: {win2._chat_messages}"
                assert win2.gemini.get_history_snapshot() == hist

                # Verify explicit clear removes in-memory messages, LLM history, and disk file
                win2.clear_chat_history()
                assert len(win2._chat_messages) == 0
                assert win2.gemini.get_history_snapshot() == []
                assert not get_conversation_file().exists()
                win2.close()
                print("PERSIST_RESTORE_CLEAR_OK", flush=True)
            except Exception:
                traceback.print_exc()
                self.quit_cleanly()
                return False
            self.quit_cleanly()
            return False

        GLib.timeout_add(120, check_after_answer)
        GLib.timeout_add(10000, lambda: (print("TEST_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

app = PersistTestApp()
sys.exit(app.run([]))
"""
        env = dict(os.environ)
        env["WLR_BACKENDS"] = "headless"
        env["WLR_LIBINPUT_NO_DEVICES"] = "1"
        env["PINEIDE_ROOT"] = str(Path(__file__).resolve().parents[1])

        with tempfile.TemporaryDirectory() as cfg_tmp:
            env["PINEIDE_CONFIG_DIR"] = cfg_tmp
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                script_path = tf.name

            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {script_path}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                )
            finally:
                try:
                    os.unlink(script_path)
                except OSError:
                    pass

        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, f"persist phoc test failed:\n{combined}")
        self.assertIn("PERSIST_RESTORE_CLEAR_OK", combined)
        self.assertNotIn("TEST_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

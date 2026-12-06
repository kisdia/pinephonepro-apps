"""Unit and headless Wayland GTK4 integration tests for PineClock."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import site

from pineclock.audio import ALARM_TONES, synthesize_tone_chunk, write_wav_bytes
from pineclock.globe_view import _build_globe_html
from pineclock.solar import day_phase, solar_elevation_deg, subsolar_point, sunrise_sunset
from pineclock.storage import AlarmItem, CityItem, ClockState, TaskItem, default_state, load_state, save_state


class PineClockCoreTests(unittest.TestCase):
    def test_solar_subsolar_and_day_night_cycle(self) -> None:
        # June solstice around 12:00 UTC: sun near Tropic of Cancer, noon near 0 deg lng
        jun_noon = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
        lat, lng = subsolar_point(jun_noon)
        self.assertGreater(lat, 20.0)
        self.assertLessEqual(lat, 23.6)
        self.assertAlmostEqual(lng, 0.0, delta=2.0)

        self.assertEqual(day_phase(51.5, 0.0, jun_noon), "day")
        self.assertEqual(day_phase(-20.0, 180.0, jun_noon), "night")
        self.assertGreater(solar_elevation_deg(lat, lng, jun_noon), 85.0)
        anti_lng = (lng % 360.0) - 180.0
        self.assertLess(solar_elevation_deg(-lat, anti_lng, jun_noon), -85.0)

        # December solstice around 12:00 UTC: southern hemisphere summer
        dec_noon = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        lat_dec, _ = subsolar_point(dec_noon)
        self.assertLess(lat_dec, -20.0)
        self.assertGreaterEqual(lat_dec, -23.6)

        # Sunrise & Sunset sanity checks
        sr_lon, ss_lon = sunrise_sunset(51.5074, -0.1278, dec_noon, "Europe/London")
        self.assertRegex(sr_lon, r"^0[78]:\d{2}$")
        self.assertRegex(ss_lon, r"^1[56]:\d{2}$")

        sr_tyo, ss_tyo = sunrise_sunset(35.6762, 139.6503, jun_noon, "Asia/Tokyo")
        self.assertRegex(sr_tyo, r"^0[45]:\d{2}$")
        self.assertRegex(ss_tyo, r"^1[89]:\d{2}$")

        sr_arc_jun, _ = sunrise_sunset(78.0, 15.0, jun_noon, "Arctic/Longyearbyen")
        self.assertEqual(sr_arc_jun, "Polar Day")
        sr_arc_dec, _ = sunrise_sunset(78.0, 15.0, dec_noon, "Arctic/Longyearbyen")
        self.assertEqual(sr_arc_dec, "Polar Night")

    def test_storage_roundtrip_alarms_tasks_and_cities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_p = Path(tmp) / "state.json"
            st = default_state()
            st.cities.append(
                CityItem(id="c-reyk", name="Reykjavik", country="Iceland", tz="Atlantic/Reykjavik", lat=64.15, lng=-21.94)
            )
            al = AlarmItem(
                id="a-test",
                hour=6,
                minute=30,
                label="Workout",
                enabled=True,
                days=[0, 2, 4],  # Mon, Wed, Fri
                tone_id="sunrise_harp",
                gentle_wake=True,
                gentle_duration_sec=180,
                max_volume_pct=90,
            )
            st.alarms.append(al)
            st.tasks.append(
                TaskItem(id="t-test", title="Charge PinePhone", due_time="21:00", priority="high", remind=True)
            )
            save_state(st, state_p)

            mode = stat.S_IMODE(state_p.stat().st_mode)
            self.assertEqual(mode, 0o600)

            loaded = load_state(state_p)
            self.assertTrue(any(c.name == "Reykjavik" for c in loaded.cities))
            self.assertTrue(any(a.id == "a-test" and a.gentle_wake and a.gentle_duration_sec == 180 for a in loaded.alarms))
            self.assertTrue(any(t.title == "Charge PinePhone" and t.remind for t in loaded.tasks))

            # Verify next_trigger picks Monday when Sunday night
            sun_night = datetime(2026, 12, 6, 22, 0)  # Dec 6, 2026 is Sunday (weekday=6)
            nxt = al.next_trigger(sun_night)
            self.assertIsNotNone(nxt)
            self.assertEqual((nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute), (2026, 12, 7, 6, 30))

    def test_procedural_tones_and_gentle_wake_intensity_ramp(self) -> None:
        self.assertGreaterEqual(len(ALARM_TONES), 10)
        for tid, _name, _desc in ALARM_TONES:
            samples = synthesize_tone_chunk(tid, duration_sec=0.8, intensity=0.8, volume=0.8)
            rms = float(np.sqrt(np.mean(samples ** 2)))
            self.assertGreater(rms, 0.02, f"Tone {tid} produced nearly silent signal")
            wav = write_wav_bytes(samples)
            self.assertTrue(wav.startswith(b"RIFF"))
            self.assertIn(b"WAVEfmt ", wav[:48])

        # Gentle wake-up progression: soft/warm -> loud/bright/assertive
        levels = [(0.05, 0.12), (0.50, 0.50), (1.00, 0.90)]
        rms_vals = []
        centroids = []
        sr = 22050
        for inten, vol in levels:
            sig = synthesize_tone_chunk("sunrise_harp", duration_sec=1.5, intensity=inten, volume=vol, sample_rate=sr)
            rms_vals.append(float(np.sqrt(np.mean(sig ** 2))))
            spec = np.abs(np.fft.rfft(sig)) + 1e-12
            freqs = np.fft.rfftfreq(len(sig), d=1.0 / sr)
            centroids.append(float(np.sum(freqs * spec) / np.sum(spec)))

        self.assertLess(rms_vals[0], rms_vals[1])
        self.assertLess(rms_vals[1], rms_vals[2])
        self.assertLess(centroids[0], centroids[2], "Expected higher harmonic brightness/intensity at end of gentle wake ramp")

    def test_globe_html_inline_js_parses_cleanly(self) -> None:
        html = _build_globe_html()
        marker = '<script src="pineclock://app/globe.gl.min.js"></script>'
        self.assertIn(marker, html)
        after = html.split(marker, 1)[1]
        js_code = after.split("<script>", 1)[1].split("</script>", 1)[0]
        if shutil.which("node"):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tf:
                tf.write(js_code)
                jsp = tf.name
            try:
                proc = subprocess.run(["node", "--check", jsp], capture_output=True, text=True, timeout=10.0)
                self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}")
            finally:
                os.unlink(jsp)


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 UI integration test")
class PineClockHeadlessUITests(unittest.TestCase):
    def test_all_five_tabs_360px_globe_alarms_tasks_stopwatch_timer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys, time
from pathlib import Path
sys.path.insert(0, os.environ["PINECLOCK_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pineclock.audio import AlarmPlayer
from pineclock.ui import PineClockApp

class DummyPlayer(AlarmPlayer):
    def start_alarm(self, *a, **kw): pass
    def preview_tone(self, *a, **kw): pass
    def test_gentle_ramp(self, *a, **kw): pass
    def stop(self): pass

class TestApp(PineClockApp):
    def __init__(self):
        super().__init__(state_path=Path(os.environ["HOME"]) / "clock_state.json", player=DummyPlayer())
        self.set_application_id("org.pinephone.PineClock.UITest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        win.globe.webview.get_settings().set_enable_write_console_messages_to_stdout(True)
        win.globe.set_paused(False)
        step = {
            "n": 0,
            "globe_polls": 0,
            "globe_done": False,
            "globe_err": None,
            "js_in_flight": False,
            "label_in_flight": False,
        }

        def tick():
            n = step["n"]
            if n == 0:
                if step["globe_err"]:
                    raise AssertionError(step["globe_err"])
                if step["globe_done"]:
                    min_w = win.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                    assert min_w <= 360, f"World tab width > 360px: {min_w}"
                    assert win.reset_globe_btn is not None
                    win._on_reset_globe_view()
                    assert not hasattr(win, "scrub_scale")
                    eu_cities = [
                        {"id": "c-lon", "name": "London", "time": "16:35", "phase": "twilight", "lat": 51.5074, "lng": -0.1278, "is_home": True},
                        {"id": "c-par", "name": "Paris", "time": "17:35", "phase": "night", "lat": 48.8566, "lng": 2.3522, "is_home": False},
                        {"id": "c-bru", "name": "Brussels", "time": "17:35", "phase": "night", "lat": 50.8503, "lng": 4.3517, "is_home": False},
                        {"id": "c-ams", "name": "Amsterdam", "time": "17:35", "phase": "night", "lat": 52.3676, "lng": 4.9041, "is_home": False},
                        {"id": "c-ber", "name": "Berlin", "time": "17:35", "phase": "night", "lat": 52.5200, "lng": 13.4050, "is_home": False},
                        {"id": "c-tyo", "name": "Tokyo", "time": "01:35", "phase": "night", "lat": 35.6762, "lng": 139.6503, "is_home": False},
                    ]
                    win.globe.update_world(eu_cities, 10.0, 4.0)
                    win.globe.focus_city(50.5, 4.0, "c-lon")
                    step["label_wait"] = 0
                    step["label_done"] = False
                    step["label_err"] = None
                    step["label_in_flight"] = False
                    step["n"] = 10
                    return True
                if step["js_in_flight"]:
                    return True
                step["globe_polls"] += 1
                step["js_in_flight"] = True
                js_probe = '''
                (function() {
                  const badge = document.getElementById('hudBadge');
                  const c = document.querySelector('#globeViz canvas');
                  const dbg = (window.__pineGlobeDebug ? window.__pineGlobeDebug() : {});
                  return JSON.stringify({
                    typeofGlobe: typeof Globe,
                    badge: badge ? badge.textContent : '',
                    hasCanvas: !!c,
                    canvasW: c ? c.width : 0,
                    canvasH: c ? c.height : 0,
                    hasNight: !!dbg.hasNight,
                    shaderCompiled: !!dbg.shaderCompiled
                  });
                })()
                '''
                def on_js(v, res):
                    import json as _json
                    step["js_in_flight"] = False
                    try:
                        info = _json.loads(v.evaluate_javascript_finish(res).to_string())
                        if (
                            info.get("hasCanvas")
                            and info.get("canvasW", 0) > 100
                            and "3D Day/Night Globe" in info.get("badge", "")
                            and info.get("hasNight")
                            and info.get("shaderCompiled")
                        ):
                            step["globe_done"] = True
                        elif step["globe_polls"] >= 35:
                            step["globe_err"] = f"3D Globe did not become ready: {info}"
                    except Exception as exc:
                        if step["globe_polls"] >= 35:
                            step["globe_err"] = f"JS probe error: {exc}"
                win.globe.webview.evaluate_javascript(js_probe, -1, None, None, None, on_js)
                return True
            if n == 10:
                if step["label_err"]:
                    raise AssertionError(step["label_err"])
                if step["label_done"]:
                    win._update_world_times(force_globe=True)
                    win._on_reset_globe_view()
                    win.view_stack.set_visible_child_name("alarms")
                    step["n"] = 2
                    return True
                step["label_wait"] += 1
                if step["label_wait"] < 4 or step["label_in_flight"]:
                    return True
                step["label_in_flight"] = True
                def on_lbl(v, res):
                    import json as _json
                    step["label_in_flight"] = False
                    try:
                        stats = _json.loads(v.evaluate_javascript_finish(res).to_string())
                        visible_ids = [lbl.get("id") for lbl in stats.get("labels", [])]
                        if (
                            stats.get("visibleCount", 0) == 5
                            and "c-tyo" not in visible_ids
                            and stats.get("overlapCount", 1) == 0
                        ):
                            step["label_done"] = True
                        else:
                            step["label_err"] = f"City labels overlapped or far-side culling failed: {stats}"
                    except Exception as exc:
                        step["label_err"] = f"Label stats error: {exc}"
                win.globe.webview.evaluate_javascript(
                    "JSON.stringify(window.__pineGlobeLabelStats ? window.__pineGlobeLabelStats() : {})",
                    -1, None, None, None, on_lbl
                )
                return True
            step["n"] += 1
            if n == 2:
                min_w = win.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                assert min_w <= 360, f"Alarms tab width > 360px: {min_w}"
                win.open_alarm_dialog(None)
                return True
            if n == 3:
                dlg = win.get_visible_dialog()
                assert dlg is not None, "Expected New Alarm dialog to be visible"
                dlg_min_w = dlg.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                assert dlg_min_w <= 350, f"Alarm dialog width > 350px: {dlg_min_w}"
                dlg.close()
                win.view_stack.set_visible_child_name("tasks")
                return True
            if n == 4:
                win.task_quick_entry.set_text("Verify PineClock offline")
                win._quick_add_task()
                assert len(win.state.tasks) == 1
                win._on_task_done_toggled(Gtk.CheckButton(active=True), win.state.tasks[0].id)
                assert win.state.tasks[0].done
                win.view_stack.set_visible_child_name("stopwatch")
                return True
            if n == 5:
                win._toggle_stopwatch()
                time.sleep(0.05)
                win._record_lap()
                assert len(win._sw_laps) == 1
                win._reset_stopwatch()
                assert len(win._sw_laps) == 0
                win.view_stack.set_visible_child_name("timer")
                return True
            if n == 6:
                win._set_timer_duration(90)
                win._toggle_timer()
                assert win._tm_running
                win._reset_timer()
                assert not win._tm_running
                min_w = win.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                assert min_w <= 360, f"Timer tab width > 360px: {min_w}"
                print("PINECLOCK_UI_OK", flush=True)
                self.quit_cleanly()
                return False
            self.quit_cleanly()
            return False

        GLib.timeout_add(250, tick)
        GLib.timeout_add(20000, lambda: (print("UI_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

sys.exit(TestApp().run([]))
"""
            env = {k: v for k, v in os.environ.items() if k != "WEBKIT_DISABLE_DMABUF_RENDERER"}
            env["HOME"] = tmp_home
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            repo_root = str(Path(__file__).resolve().parents[2])
            user_site = site.getusersitepackages()
            env["PINECLOCK_ROOT"] = repo_root
            env["PYTHONPATH"] = f"{repo_root}:{user_site}"

            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                sp = tf.name
            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {sp}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                )
            finally:
                try:
                    os.unlink(sp)
                except OSError:
                    pass

            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertEqual(proc.returncode, 0, f"PineClock UI test failed:\n{combined}")
            self.assertIn("PINECLOCK_UI_OK", combined)
            self.assertNotIn("Failed to set text", combined)
            self.assertNotIn("CONSOLE JS ERROR", combined)
            self.assertNotIn("SyntaxError", combined)
            self.assertNotIn("UI_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

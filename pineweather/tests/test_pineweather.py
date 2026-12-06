"""Unit and headless Wayland GTK4 integration tests for PineWeather."""

from __future__ import annotations

import os
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pineweather.globe_view import _build_weather_globe_html
from pineweather.models import (
    DEFAULT_GRID_LATS,
    DEFAULT_GRID_LNGS,
    SavedLocation,
    aurora_min_lat,
    build_fallback_bundle,
    default_state,
    deg_to_compass,
    format_temp,
    format_wind,
    load_cached_bundle,
    load_state,
    save_cached_bundle,
    save_state,
    subsolar_point,
    wmo_info,
)
from pineweather.weather_api import (
    derive_storm_alerts,
    parse_gdacs_alerts,
    parse_global_grid,
    parse_location_forecast,
    parse_space_weather,
)


class PineWeatherCoreTests(unittest.TestCase):
    def test_wmo_solar_and_aurora_math(self) -> None:
        ico_day, lbl, sev = wmo_info(95, is_day=True)
        self.assertEqual(ico_day, "⛈")
        self.assertIn("Thunderstorm", lbl)
        self.assertTrue(sev)

        ico_night, lbl_clear, sev_clear = wmo_info(0, is_day=False)
        self.assertEqual(ico_night, "☾")
        self.assertEqual(lbl_clear, "Clear sky")
        self.assertFalse(sev_clear)

        self.assertEqual(deg_to_compass(0), "N")
        self.assertEqual(deg_to_compass(90), "E")
        self.assertEqual(deg_to_compass(225), "SW")
        self.assertEqual(format_temp(20.0, "C"), "20°C")
        self.assertEqual(format_temp(20.0, "F"), "68°F")
        self.assertEqual(format_wind(100.0, "kmh"), "100 km/h")
        self.assertEqual(format_wind(100.0, "mph"), "62 mph")

        jun = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
        lat_j, lng_j = subsolar_point(jun)
        self.assertGreater(lat_j, 20.0)
        self.assertAlmostEqual(lng_j, 0.0, delta=2.0)

        self.assertGreater(aurora_min_lat(1.0), aurora_min_lat(7.0))
        self.assertLessEqual(aurora_min_lat(8.0), 49.0)

    def test_parsers_open_meteo_grid_swpc_gdacs_and_alerts(self) -> None:
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        loc = SavedLocation("London", "United Kingdom", 51.5074, -0.1278, "Europe/London")

        times = [(now + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(76)]
        h_obj = {
            "time": times,
            "temperature_2m": [12.0 + (i % 6) for i in range(76)],
            "apparent_temperature": [10.5 for _ in range(76)],
            "cloud_cover": [80.0 if i == 5 else 35.0 for i in range(76)],
            "precipitation": [9.5 if i == 5 else 0.0 for i in range(76)],
            "rain": [9.5 if i == 5 else 0.0 for i in range(76)],
            "precipitation_probability": [90 if i == 5 else 15 for i in range(76)],
            "wind_speed_10m": [42.0 if i == 5 else 14.0 for i in range(76)],
            "wind_direction_10m": [240.0 for _ in range(76)],
            "wind_gusts_10m": [78.0 if i == 5 else 22.0 for i in range(76)],
            "weather_code": [95 if i == 5 else 2 for i in range(76)],
            "relative_humidity_2m": [75 for _ in range(76)],
            "surface_pressure": [1005.0 for _ in range(76)],
            "uv_index": [1.5 for _ in range(76)],
            "is_day": [1 for _ in range(76)],
        }
        d_dates = [(now + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(4)]
        d_obj = {
            "time": d_dates,
            "weather_code": [95, 61, 2, 1],
            "temperature_2m_max": [17.0, 14.0, 13.0, 15.0],
            "temperature_2m_min": [8.0, 7.0, 6.0, 7.0],
            "precipitation_sum": [12.4, 3.2, 0.0, 0.2],
            "precipitation_probability_max": [90, 60, 10, 20],
            "wind_speed_10m_max": [42.0, 25.0, 18.0, 14.0],
            "wind_gusts_10m_max": [78.0, 38.0, 26.0, 22.0],
            "wind_direction_10m_dominant": [240.0, 210.0, 190.0, 180.0],
            "sunrise": [f"{ds}T07:50" for ds in d_dates],
            "sunset": [f"{ds}T15:52" for ds in d_dates],
        }
        tz_name, _off, hourly, daily = parse_location_forecast(
            {"timezone": "UTC", "utc_offset_seconds": 0, "hourly": h_obj, "daily": d_obj},
            loc,
            now_utc=now,
        )
        self.assertEqual(tz_name, "UTC")
        self.assertEqual(len(hourly), 72)
        self.assertEqual(len(daily), 4)
        self.assertEqual(hourly[5].wmo_code, 95)

        n_pts = len(DEFAULT_GRID_LATS) * len(DEFAULT_GRID_LNGS)
        grid_payload = [{"hourly": h_obj} for _ in range(n_pts)]
        grid = parse_global_grid(grid_payload, now_utc=now)
        self.assertIsNotNone(grid)
        self.assertEqual(len(grid.temp), 72)
        self.assertEqual(len(grid.temp[0]), n_pts)

        sw = parse_space_weather(
            scales={
                "0": {"DateStamp": "2026-12-06", "TimeStamp": "16:00:00", "R": {"Scale": "1", "Text": "minor"}, "S": {"Scale": "0", "Text": "none"}, "G": {"Scale": "2", "Text": "moderate"}},
                "1": {"DateStamp": "2026-12-07", "R": {"MinorProb": "25", "MajorProb": "5"}, "S": {"Prob": "10"}, "G": {"Scale": "2", "Text": "moderate"}},
                "2": {"DateStamp": "2026-12-08", "R": {"MinorProb": "15", "MajorProb": "1"}, "S": {"Prob": "5"}, "G": {"Scale": "1", "Text": "minor"}},
            },
            kp_rows=[{"Kp": 3.7}, {"Kp": 6.0}],
            wind_rows=[{"proton_speed": 612}],
            mag_rows=[{"bt": 14.2, "bz_gsm": -9.5}],
            flare_rows=[{"current_class": "M3.4", "max_class": "M4.1"}],
        )
        self.assertEqual(sw.g_scale, 2)
        self.assertEqual(sw.kp_index, 6.0)
        self.assertEqual(sw.solar_wind_km_s, 612)
        self.assertEqual(sw.xray_class, "M4.1")
        self.assertEqual(len(sw.outlook_days), 2)

        gd = parse_gdacs_alerts(
            {
                "features": [
                    {
                        "geometry": {"coordinates": [125.0, 18.0]},
                        "properties": {"eventtype": "TC", "eventid": 11, "name": "Cyclone Alpha", "country": "Philippines", "alertlevel": "Red", "iscurrent": "true", "todate": "2026-12-06T12:00:00"},
                    },
                    {
                        "geometry": {"coordinates": [-80.0, 25.0]},
                        "properties": {"eventtype": "TC", "eventid": 12, "name": "Old Storm", "country": "USA", "alertlevel": "Orange", "iscurrent": "false", "todate": "2026-10-01T12:00:00"},
                    },
                ]
            },
            now_utc=now,
        )
        self.assertEqual(len(gd), 1)
        self.assertEqual(gd[0].severity, "extreme")

        alerts = derive_storm_alerts(hourly, loc, grid, gdacs=gd)
        cats = {a.category for a in alerts}
        self.assertIn("cyclone", cats)
        self.assertIn("thunderstorm", cats)
        self.assertIn("wind", cats)

    def test_state_and_cache_0600_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "state.json"
            cp = Path(tmp) / "cache.json"
            st = default_state()
            st.temp_unit = "F"
            st.wind_unit = "mph"
            st.active_layer = "rain"
            save_state(st, sp)
            self.assertEqual(stat.S_IMODE(sp.stat().st_mode), 0o600)
            loaded = load_state(sp)
            self.assertEqual(loaded.temp_unit, "F")
            self.assertEqual(loaded.active_layer, "rain")

            bundle = build_fallback_bundle(st.locations[0])
            save_cached_bundle(bundle, cp)
            self.assertEqual(stat.S_IMODE(cp.stat().st_mode), 0o600)
            cached = load_cached_bundle(cp)
            self.assertIsNotNone(cached)
            self.assertEqual(len(cached.hourly), 72)
            self.assertEqual(cached.location.name, bundle.location.name)

    def test_globe_html_inline_js_parses_cleanly(self) -> None:
        html = _build_weather_globe_html()
        marker = '<script src="pineweather://app/globe.gl.min.js"></script>'
        self.assertIn(marker, html)
        js_code = html.split(marker, 1)[1].split("<script>", 1)[1].split("</script>", 1)[0]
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
class PineWeatherHeadlessUITests(unittest.TestCase):
    def test_360px_weather_globe_layers_slider_forecast_alerts_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.environ["PINEWEATHER_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pineweather.models import build_fallback_bundle
from pineweather.ui import PineWeatherApp

class TestApp(PineWeatherApp):
    def __init__(self):
        super().__init__(
            state_path=Path(os.environ["HOME"]) / "state.json",
            offline_only=True,
            initial_bundle=build_fallback_bundle(),
        )
        self.set_application_id("org.pinephone.PineWeather.UITest")

    def do_activate(self):
        super().do_activate()
        win = self._window
        win.globe.webview.get_settings().set_enable_write_console_messages_to_stdout(True)
        win.globe.set_paused(False)
        step = {"n": 0, "polls": 0, "done": False, "err": None, "in_flight": False, "lbl_done": False, "lbl_err": None, "lbl_in_flight": False}

        def tick():
            n = step["n"]
            if n == 0:
                if step["err"]:
                    raise AssertionError(step["err"])
                if step["done"]:
                    min_w = win.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                    assert min_w <= 360, f"PineWeather width > 360px: {min_w}"
                    for lyr in ("clouds", "rain", "wind", "space", "temp"):
                        win.set_layer(lyr)
                        assert win.state.active_layer == lyr
                    win.set_hour_index(24)
                    assert win._hour_idx == 24
                    win.set_hour_index(60)
                    assert win._hour_idx == 60
                    win.toggle_timelapse()
                    assert win._playing
                    win.toggle_timelapse()
                    assert not win._playing
                    win.toggle_temp_unit()
                    assert win.state.temp_unit == "F"
                    win.toggle_temp_unit()
                    assert win.state.temp_unit == "C"
                    win.open_location_dialog()
                    step["lbl_wait"] = 0
                    step["n"] = 1
                    return True
                if step["in_flight"]:
                    return True
                step["polls"] += 1
                step["in_flight"] = True
                def on_dbg(v, res):
                    import json as _json
                    step["in_flight"] = False
                    try:
                        d = _json.loads(v.evaluate_javascript_finish(res).to_string())
                        if d.get("globeReady") and d.get("hasNight") and d.get("hasWeather") and d.get("shaderCompiled"):
                            step["done"] = True
                        elif step["polls"] >= 40:
                            step["err"] = f"Weather globe not ready: {d}"
                    except Exception as exc:
                        if step["polls"] >= 40:
                            step["err"] = f"JS probe error: {exc}"
                win.globe.webview.evaluate_javascript(
                    "JSON.stringify(window.__pineWeatherDebug ? window.__pineWeatherDebug() : {})",
                    -1, None, None, None, on_dbg
                )
                return True
            if n == 1:
                dlg = win.get_visible_dialog()
                if dlg is not None:
                    dlg.close()
                step["lbl_wait"] += 1
                if step["lbl_wait"] < 3:
                    return True
                if step["lbl_err"]:
                    raise AssertionError(step["lbl_err"])
                if step["lbl_done"]:
                    print("PINEWEATHER_UI_OK", flush=True)
                    self.quit_cleanly()
                    return False
                if step["lbl_in_flight"]:
                    return True
                step["lbl_in_flight"] = True
                def on_lbl(v, res):
                    import json as _json
                    step["lbl_in_flight"] = False
                    try:
                        stats = _json.loads(v.evaluate_javascript_finish(res).to_string())
                        if stats.get("visibleCount", 0) >= 1 and stats.get("overlapCount", 1) == 0:
                            step["lbl_done"] = True
                        elif step["lbl_wait"] >= 10:
                            step["lbl_err"] = f"City label overlap check failed: {stats}"
                    except Exception as exc:
                        if step["lbl_wait"] >= 10:
                            step["lbl_err"] = f"Label stats error: {exc}"
                win.globe.webview.evaluate_javascript(
                    "JSON.stringify(window.__pineWeatherLabelStats ? window.__pineWeatherLabelStats() : {})",
                    -1, None, None, None, on_lbl
                )
                return True
            return False

        GLib.timeout_add(250, tick)
        GLib.timeout_add(22000, lambda: (print("UI_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

sys.exit(TestApp().run([]))
"""
            env = {k: v for k, v in os.environ.items() if k != "WEBKIT_DISABLE_DMABUF_RENDERER"}
            env["HOME"] = tmp_home
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            repo_root = str(Path(__file__).resolve().parents[2])
            user_site = site.getusersitepackages()
            env["PINEWEATHER_ROOT"] = repo_root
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
            self.assertEqual(proc.returncode, 0, f"PineWeather UI test failed:\n{combined}")
            self.assertIn("PINEWEATHER_UI_OK", combined)
            self.assertNotIn("CONSOLE JS ERROR", combined)
            self.assertNotIn("SyntaxError", combined)
            self.assertNotIn("UI_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

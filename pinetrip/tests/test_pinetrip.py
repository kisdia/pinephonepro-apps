"""Unit and packaging tests for PineTrip."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from pinetrip import APP_ID, APP_NAME
from pinetrip.app import (
    is_blocked_app_deep_link,
    is_external_scheme,
    is_trip_origin_uri,
    next_unique_download_path,
    section_url_for_origin,
)
from pinetrip.config import DEFAULT_CONFIG, load_config, save_config


class PineTripHelperTests(unittest.TestCase):
    def test_blocked_app_deep_links(self) -> None:
        self.assertTrue(is_blocked_app_deep_link("ctripglobal://mytrip/home?"))
        self.assertTrue(is_blocked_app_deep_link("trip://flights/search"))
        self.assertTrue(is_blocked_app_deep_link("https://tripcom.go.link?adj_t=123"))
        self.assertTrue(is_blocked_app_deep_link("https://www.trip.com/m/downapp?locale=en-gb"))
        self.assertFalse(is_blocked_app_deep_link("https://uk.trip.com/flights/"))
        self.assertFalse(is_blocked_app_deep_link("https://verify.trip.com/static/tripVerify.html"))

    def test_external_schemes(self) -> None:
        self.assertTrue(is_external_scheme("tel:+441234567890"))
        self.assertTrue(is_external_scheme("mailto:support@trip.com"))
        self.assertFalse(is_external_scheme("https://www.trip.com/"))

    def test_trip_origin_check(self) -> None:
        self.assertTrue(is_trip_origin_uri("https://www.trip.com/"))
        self.assertTrue(is_trip_origin_uri("https://uk.trip.com/hotels/"))
        self.assertTrue(is_trip_origin_uri("https://accounts.ctrip.com/login"))
        self.assertFalse(is_trip_origin_uri("https://example.com/"))
        self.assertFalse(is_trip_origin_uri("https://nottrip.com/"))

    def test_section_url_preserves_regional_host(self) -> None:
        self.assertEqual(
            section_url_for_origin("https://uk.trip.com/hotels/london", "/flights/"),
            "https://uk.trip.com/flights/",
        )
        self.assertEqual(
            section_url_for_origin("https://fr.trip.com/", "trains/"),
            "https://fr.trip.com/trains/",
        )
        self.assertEqual(
            section_url_for_origin("https://accounts.google.com/auth", "/hotels/"),
            "https://www.trip.com/hotels/",
        )

    def test_unique_download_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            p1 = next_unique_download_path(d, "../subdir/itinerary.pdf")
            self.assertEqual(p1.name, "itinerary.pdf")
            p1.write_bytes(b"pdf1")
            p2 = next_unique_download_path(d, "itinerary.pdf")
            self.assertEqual(p2.name, "itinerary_1.pdf")

    def test_config_round_trip_and_permissions(self) -> None:
        old = os.environ.get("PINETRIP_CONFIG_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PINETRIP_CONFIG_DIR"] = tmp
            try:
                cfg = load_config()
                self.assertEqual(cfg, DEFAULT_CONFIG)
                cfg["zoom_level"] = 0.9
                cfg["allow_geolocation"] = True
                cfg["last_region_origin"] = "https://uk.trip.com"
                save_config(cfg)

                reloaded = load_config()
                self.assertEqual(reloaded["zoom_level"], 0.9)
                self.assertTrue(reloaded["allow_geolocation"])
                self.assertEqual(reloaded["last_region_origin"], "https://uk.trip.com")

                cfg_file = Path(tmp) / "config.json"
                mode = stat.S_IMODE(cfg_file.stat().st_mode)
                self.assertEqual(mode, 0o600)
            finally:
                if old is None:
                    os.environ.pop("PINETRIP_CONFIG_DIR", None)
                else:
                    os.environ["PINETRIP_CONFIG_DIR"] = old

    def test_packaging_files(self) -> None:
        pkg_dir = Path(__file__).resolve().parent.parent / "packaging"
        desktop = pkg_dir / f"{APP_ID}.desktop"
        svg = pkg_dir / f"{APP_ID}.svg"
        self.assertTrue(desktop.is_file())
        self.assertTrue(svg.is_file())

        text = desktop.read_text(encoding="utf-8")
        self.assertIn(f"Name={APP_NAME}", text)
        self.assertIn(f"Icon={APP_ID}", text)
        self.assertIn("Exec=/home/mobian/.local/bin/pinetrip", text)

        root = ET.fromstring(svg.read_text(encoding="utf-8"))
        self.assertTrue(root.tag.endswith("svg"))


if __name__ == "__main__":
    unittest.main()

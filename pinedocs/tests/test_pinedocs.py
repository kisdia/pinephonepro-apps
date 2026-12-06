"""Unit and headless Wayland GTK4 integration tests for PineDocs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pinedocs.models import DocEntry
from pinedocs.scraper import (
    fetch_online_docs,
    parse_pine64_full_html,
    parse_pine64_wiki_html,
)
from pinedocs.store import DocStore, sanitize_fts_query


class PineDocsStoreTests(unittest.TestCase):
    def test_bundled_offline_docs_load_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_p = Path(tmp) / "pinedocs.db"
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Network should not be called")):
                store = DocStore(db_path=db_p)
            counts = store.category_counts()
            self.assertGreater(counts["all"], 100)
            for cat in ("pine64_full", "wiki_modem", "mobian", "kernel", "drivers", "firmware", "bootloaders"):
                self.assertGreater(counts.get(cat, 0), 0, f"Missing docs for category {cat}")
            stats = store.get_stats()
            self.assertGreater(int(stats["total_docs"]), 100)

    def test_fts5_search_ranking_snippets_and_special_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = DocStore(db_path=Path(tmp) / "pinedocs.db")
            queries = [
                "Tow-Boot",
                "brcmfmac43455-sdio",
                "BCM4345C0.hcd",
                "rk818_battery.patch",
                "EG25-G",
                "6.18",
                "u-boot",
                "privacy switch",
                "/dev/mmcblk1p1",
                'foo:"bar"*()',
            ]
            for q in queries[:9]:
                hits = store.search(query=q, category="all")
                self.assertGreater(len(hits), 0, f"Expected matches for query {q!r}")
                self.assertTrue(any("«" in h.snippet or h.title for h in hits), q)

            # Arbitrary symbol-laden query must never raise SQLite FTS errors
            self.assertEqual(sanitize_fts_query("///---***"), "")
            store.search(query=queries[9], category="all")
            store.search(query="///---***", category="all")

    def test_bookmarks_and_prev_next_navigation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = DocStore(db_path=Path(tmp) / "pinedocs.db")
            hits = store.search(category="kernel")
            self.assertGreaterEqual(len(hits), 3)
            first, second, third = hits[0].slug, hits[1].slug, hits[2].slug

            prev_s, next_s = store.get_neighbors(second, category="kernel")
            self.assertEqual(prev_s, first)
            self.assertEqual(next_s, third)

            self.assertFalse(store.is_bookmarked(second))
            self.assertTrue(store.toggle_bookmark(second))
            self.assertTrue(store.is_bookmarked(second))

            saved_hits = store.search(category="saved")
            self.assertEqual([h.slug for h in saved_hits], [second])
            self.assertTrue(saved_hits[0].bookmarked)

            self.assertFalse(store.toggle_bookmark(second))
            self.assertEqual(store.search(category="saved"), [])

    def test_scraper_parsers_and_offline_sync_resilience(self) -> None:
        sample_full = """
        <html><body>
          <header><nav><a href="/">Home</a></nav></header>
          <main>
            <h1>PinePhone Pro (Single Page)</h1>
            <h1 id="intro">Introduction</h1>
            <p>Flagship Linux smartphone based on RK3399S.</p>
            <h2 id="boot_order">Boot order</h2>
            <p>SPI -> eMMC -> <code>microSD</code> card.</p>
            <table><tr><th>Media</th><th>Device</th></tr><tr><td>eMMC</td><td>mmcblk2</td></tr></table>
            <pre><code class="language-bash">lsblk -f</code></pre>
            <h2>Get in touch</h2>
            <p>Footer link</p>
          </main>
          <footer><p>Copyright</p></footer>
        </body></html>
        """
        parsed_full = parse_pine64_full_html(sample_full, updated_at="2026-12-06")
        self.assertEqual(len(parsed_full), 2)
        self.assertEqual(parsed_full[1].title, "Boot order")
        self.assertIn("| Media | Device |", parsed_full[1].content_md)
        self.assertIn("```bash\nlsblk -f\n```", parsed_full[1].content_md)

        sample_wiki = """
        <html><body><div id="mw-content-text"><div class="mw-parser-output">
          <div id="toc">Table of contents</div>
          <h2><span class="mw-headline" id="Contents">Contents</span></h2>
          <h2><span class="mw-headline" id="Modem">Modem</span><span class="mw-editsection">[edit]</span></h2>
          <p>The Quectel <b>EG25-G</b> modem uses USB ID <code>2c7c:0125</code> and AT commands over UART/USB.</p>
        </div></div></body></html>
        """
        parsed_wiki = parse_pine64_wiki_html(sample_wiki, updated_at="2026-12-06")
        self.assertEqual(len(parsed_wiki), 1)
        self.assertEqual(parsed_wiki[0].category, "wiki_modem")
        self.assertNotIn("[edit]", parsed_wiki[0].content_md)
        self.assertIn("2c7c:0125", parsed_wiki[0].content_md)

        with tempfile.TemporaryDirectory() as tmp:
            store = DocStore(db_path=Path(tmp) / "pinedocs.db")
            before_count = int(store.get_stats()["total_docs"])
            curated_slug = "firmware-complete-matrix"
            store.toggle_bookmark(curated_slug)

            with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
                entries, warnings = fetch_online_docs(timeout=1.0)
                self.assertEqual(entries, [])
                self.assertGreater(len(warnings), 0)

            self.assertEqual(store.replace_sources(entries), 0)
            self.assertEqual(int(store.get_stats()["total_docs"]), before_count)
            self.assertTrue(store.is_bookmarked(curated_slug))

            fresh = DocEntry(
                slug="pine64-test-refresh",
                category="pine64_full",
                source_name="PINE64 Official Docs",
                source_url="https://pine64.org/documentation/PinePhone_Pro/_full/",
                breadcrumb="Pine64 Docs › Refresh",
                title="Refresh Section",
                summary="Updated section",
                content_md="# Refresh Section\n\nUpdated body.",
                sort_order=10,
                updated_at="2026-12-06",
            )
            self.assertEqual(store.replace_sources([fresh]), 1)
            self.assertIsNotNone(store.get_doc(curated_slug))
            self.assertTrue(store.is_bookmarked(curated_slug))
            self.assertIsNotNone(store.get_doc("pine64-test-refresh"))


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 UI integration test")
class PineDocsHeadlessUITests(unittest.TestCase):
    def test_browse_search_reader_find_zoom_bookmark_fit_360px(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.environ["PINEDOCS_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pinedocs.store import DocStore
from pinedocs.ui import PineDocsApp

store = DocStore(db_path=Path(os.environ["HOME"]) / "test_pinedocs.db")

class TestApp(PineDocsApp):
    def __init__(self):
        super().__init__(store=store)
        self.set_application_id("org.pinephone.PineDocs.UITest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        step = {"n": 0}

        def tick():
            n = step["n"]
            step["n"] += 1
            if n == 0:
                min_w, _nat_w, _, _ = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                assert min_w <= 360, f"Browse width exceeded 360px: {min_w}"
                assert len(win._hits) > 80
                win._cat_buttons["firmware"].set_active(True)
                return True
            if n == 1:
                assert len(win._hits) >= 1
                win._cat_buttons["all"].set_active(True)
                win.search_entry.set_text("rk818")
                win._run_search()
                return True
            if n == 2:
                assert len(win._hits) >= 1, "Expected rk818 search results"
                win.open_doc("firmware-complete-matrix")
                return True
            if n == 3:
                assert win.nav_view.get_visible_page() == win.reader_page
                min_w_r, _, _, _ = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                assert min_w_r <= 360, f"Reader width exceeded 360px: {min_w_r}"
                win._adjust_font_scale(+0.12)
                win.find_btn.set_active(True)
                win.find_entry.set_text("brcmfmac")
                win._render_current_doc()
                assert "hit(s)" in win.find_count_lbl.get_text() and not win.find_count_lbl.get_text().startswith("0 ")
                win._on_toggle_current_bookmark()
                assert win.store.is_bookmarked("firmware-complete-matrix")
                win.nav_view.pop()
                print("PINEDOCS_UI_OK", flush=True)
                self.quit_cleanly()
                return False
            self.quit_cleanly()
            return False

        GLib.timeout_add(160, tick)
        GLib.timeout_add(12000, lambda: (print("UI_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

sys.exit(TestApp().run([]))
"""
            env = dict(os.environ)
            env["HOME"] = tmp_home
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            env["PINEDOCS_ROOT"] = str(Path(__file__).resolve().parents[2])

            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                sp = tf.name
            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {sp}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=25.0,
                )
            finally:
                try:
                    os.unlink(sp)
                except OSError:
                    pass

            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertEqual(proc.returncode, 0, f"PineDocs UI test failed:\n{combined}")
            self.assertIn("PINEDOCS_UI_OK", combined)
            self.assertNotIn("Failed to set text", combined)
            self.assertNotIn("UI_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

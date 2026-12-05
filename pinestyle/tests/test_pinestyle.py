"""Unit and headless Wayland GTK4 integration tests for PineStyle."""

from __future__ import annotations

import os
import shutil
import site
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pinestyle.favorites import DesktopCatalog, FavoritesManager
from pinestyle.icons import IconOverrideManager, generate_custom_svg


class PineStyleCoreTests(unittest.TestCase):
    def test_favorites_reordering_add_remove_sort_and_undo(self) -> None:
        store = ["org.gnome.Calls.desktop", "sm.puri.Chatty.desktop", "org.pinephone.PineCamera.desktop"]
        fm = FavoritesManager(getter=lambda: list(store), setter=lambda v: (store.__setitem__(slice(None), v), True)[1])

        self.assertEqual(fm.move_up("sm.puri.Chatty.desktop"), [
            "sm.puri.Chatty.desktop",
            "org.gnome.Calls.desktop",
            "org.pinephone.PineCamera.desktop",
        ])
        self.assertEqual(fm.move_to_index("org.pinephone.PineCamera.desktop", 0), [
            "org.pinephone.PineCamera.desktop",
            "sm.puri.Chatty.desktop",
            "org.gnome.Calls.desktop",
        ])
        self.assertEqual(fm.add_favorite("org.pinephone.PineCall.desktop"), [
            "org.pinephone.PineCamera.desktop",
            "sm.puri.Chatty.desktop",
            "org.gnome.Calls.desktop",
            "org.pinephone.PineCall.desktop",
        ])
        self.assertEqual(fm.remove_favorite("org.gnome.Calls.desktop"), [
            "org.pinephone.PineCamera.desktop",
            "sm.puri.Chatty.desktop",
            "org.pinephone.PineCall.desktop",
        ])
        fm.sort_alpha({
            "org.pinephone.PineCamera.desktop": "Camera",
            "sm.puri.Chatty.desktop": "Chats",
            "org.pinephone.PineCall.desktop": "AI Call",
        })
        self.assertEqual(store[0], "org.pinephone.PineCall.desktop")
        self.assertTrue(fm.can_undo())
        fm.undo()
        self.assertEqual(store, [
            "org.pinephone.PineCamera.desktop",
            "sm.puri.Chatty.desktop",
            "org.pinephone.PineCall.desktop",
        ])

    def test_catalog_precedence_and_icon_override_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_dir = root / "sys_apps"
            user_dir = root / "user_apps"
            data_dir = root / "pinestyle_data"
            sys_dir.mkdir(parents=True)
            user_dir.mkdir(parents=True)

            # System app
            (sys_dir / "org.example.Dialer.desktop").write_text(
                "# Keep this comment\n[Desktop Entry]\nType=Application\nName=Dialer\nIcon=phone-symbolic\nExec=dialer\n",
                encoding="utf-8",
            )
            # Hidden system app
            (sys_dir / "org.example.Hidden.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Secret\nNoDisplay=true\nIcon=lock\n",
                encoding="utf-8",
            )
            # Existing user app
            (user_dir / "org.example.Notes.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Notes\nIcon=notes-orig\nCategories=Utility;\n",
                encoding="utf-8",
            )

            mgr = IconOverrideManager(
                user_apps_dir=user_dir,
                system_apps_dirs=[sys_dir],
                data_dir=data_dir,
                refresh_caches=False,
            )
            cat = DesktopCatalog(user_apps_dir=user_dir, system_apps_dirs=[sys_dir])

            # Apply generated SVG override to system app
            svg_path = mgr.apply_generated_svg_icon(
                "org.example.Dialer.desktop", glyph_id="phone", palette_id="emerald", shape="circle"
            )
            self.assertTrue(Path(svg_path).exists())
            self.assertIn("<svg", Path(svg_path).read_text(encoding="utf-8"))
            self.assertTrue((user_dir / "org.example.Dialer.desktop").exists())
            self.assertIn("# Keep this comment", (user_dir / "org.example.Dialer.desktop").read_text(encoding="utf-8"))

            # Catalog reflects override
            scanned = cat.scan(favorites=["org.example.Dialer.desktop"], custom_ids=mgr.custom_desktop_ids())
            self.assertEqual(scanned["org.example.Dialer.desktop"].icon, svg_path)
            self.assertTrue(scanned["org.example.Dialer.desktop"].is_custom_icon)
            visible_ids = [a.desktop_id for a in cat.list_visible_apps()]
            self.assertNotIn("org.example.Hidden.desktop", visible_ids)

            # Reset removes user copy of system app + deletes custom SVG
            self.assertTrue(mgr.reset_icon("org.example.Dialer.desktop"))
            self.assertFalse((user_dir / "org.example.Dialer.desktop").exists())
            self.assertFalse(Path(svg_path).exists())

            # Image icon override on pre-existing user app preserves entry & resets Icon=
            sample_png = root / "custom.png"
            sample_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            copied = mgr.apply_image_icon("org.example.Notes.desktop", sample_png)
            self.assertTrue(Path(copied).exists())
            self.assertIn(f"Icon={copied}", (user_dir / "org.example.Notes.desktop").read_text(encoding="utf-8"))
            self.assertTrue(mgr.reset_icon("org.example.Notes.desktop"))
            notes_txt = (user_dir / "org.example.Notes.desktop").read_text(encoding="utf-8")
            self.assertIn("Icon=notes-orig", notes_txt)
            self.assertIn("Categories=Utility;", notes_txt)

    def test_generate_custom_svg_shapes(self) -> None:
        svg = generate_custom_svg("sparkle", "cyber", shape="squircle")
        self.assertIn('rx="42"', svg)
        self.assertIn("#ff2a85", svg)


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 UI integration test")
class PineStyleHeadlessUITests(unittest.TestCase):
    def test_ui_favorites_reorder_icon_dialog_and_360px_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys, tempfile
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pinestyle.favorites import DesktopCatalog, FavoritesManager
from pinestyle.icons import IconOverrideManager
from pinestyle.ui import PineStyleApp

root = Path(os.environ["HOME"])
sys_dir = root / "sys_apps"
user_dir = root / ".local" / "share" / "applications"
data_dir = root / ".local" / "share" / "pinestyle"
sys_dir.mkdir(parents=True)
user_dir.mkdir(parents=True)

for did, nm, ic in (
    ("org.test.Calls.desktop", "Calls", "call-start-symbolic"),
    ("org.test.Notes.desktop", "Notes", "accessories-text-editor-symbolic"),
    ("org.test.Maps.desktop", "Maps", "mark-location-symbolic"),
):
    (sys_dir / did).write_text(f"[Desktop Entry]\\nType=Application\\nName={nm}\\nIcon={ic}\\n", encoding="utf-8")

fav_store = ["org.test.Calls.desktop", "org.test.Notes.desktop"]
fm = FavoritesManager(getter=lambda: list(fav_store), setter=lambda v: (fav_store.__setitem__(slice(None), v), True)[1])
cat = DesktopCatalog(user_apps_dir=user_dir, system_apps_dirs=[sys_dir])
im = IconOverrideManager(user_apps_dir=user_dir, system_apps_dirs=[sys_dir], data_dir=data_dir, refresh_caches=False)

class TestApp(PineStyleApp):
    def __init__(self):
        super().__init__(catalog=cat, favorites=fm, icons=im)
        self.set_application_id("org.pinephone.PineStyle.UITest")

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
                for tab in ("favorites", "icons", "look"):
                    win.view_stack.set_visible_child_name(tab)
                    cw, _, _, _ = win.view_stack.get_child_by_name(tab).measure(Gtk.Orientation.HORIZONTAL, -1)
                    assert cw <= 360, f"Tab {tab} min width exceeded 360px: {cw}"
                win.view_stack.set_visible_child_name("favorites")
                fm.move_up("org.test.Notes.desktop")
                fm.add_favorite("org.test.Maps.desktop")
                win.refresh_all()
                assert fav_store[0] == "org.test.Notes.desktop"
                assert "org.test.Maps.desktop" in fav_store
                win.open_edit_icon_dialog(win._apps_by_id["org.test.Calls.desktop"])
                return True
            if n == 1:
                dlg = win.get_visible_dialog()
                if dlg is not None:
                    dlg.close()
                im.apply_generated_svg_icon("org.test.Calls.desktop", glyph_id="phone", palette_id="emerald")
                win.refresh_all()
                assert win._apps_by_id["org.test.Calls.desktop"].is_custom_icon
                print("PINESTYLE_UI_OK", flush=True)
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
            self.assertEqual(proc.returncode, 0, f"PineStyle UI test failed:\n{combined}")
            self.assertIn("PINESTYLE_UI_OK", combined)
            self.assertNotIn("Broken accounting of active state", combined)
            self.assertNotIn("Failed to set text", combined)
            self.assertNotIn("UI_TIMEOUT", combined)


if __name__ == "__main__":
    unittest.main()

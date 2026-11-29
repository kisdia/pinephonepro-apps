"""Entry point for PineNav."""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path
from typing import Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from . import APP_ID, APP_VERSION
from .ui import PineNavWindow


class PineNavApp(Adw.Application):
    """Libadwaita application container for PineNav."""

    def __init__(self, start_offline: bool = False) -> None:
        super().__init__(application_id=APP_ID)
        self.start_offline = start_offline
        self.window: Optional[PineNavWindow] = None
        self._css_loaded = False

    def _on_unix_signal(self) -> bool:
        if self.window is not None:
            self.window.close()
        self.quit()
        return GLib.SOURCE_REMOVE

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_unix_signal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_unix_signal)

    def do_activate(self) -> None:
        if not self._css_loaded:
            css_path = Path(__file__).with_name("style.css")
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )
            self._css_loaded = True

        if self.window is None:
            try:
                self.window = PineNavWindow(self, start_offline=self.start_offline)
            except Exception:
                self.quit()
                raise
        self.window.present()

    def do_shutdown(self) -> None:
        if self.window is not None:
            self.window.cleanup()
            self.window = None
        Adw.Application.do_shutdown(self)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pinenav",
        description="PineNav — OpenStreetMap GPS Navigation with Offline Maps",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Start with strict Offline Mode enabled",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"PineNav {APP_VERSION}",
    )
    args, remaining = parser.parse_known_args(argv)
    app = PineNavApp(start_offline=args.offline)
    return int(app.run([sys.argv[0], *remaining]))


if __name__ == "__main__":
    raise SystemExit(main())

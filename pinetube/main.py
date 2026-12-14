"""CLI entrypoint for PineTube."""

from __future__ import annotations

import os
import signal
import sys

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

from .ui import PineTubeApp


def main(argv: list[str] | None = None) -> int:
    app = PineTubeApp()
    got_signal = False

    def _handle_signal(*_args) -> bool:
        nonlocal got_signal
        got_signal = True
        app.quit_cleanly()
        return GLib.SOURCE_REMOVE

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _handle_signal)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _handle_signal)
    rc = app.run(argv if argv is not None else sys.argv)
    if got_signal:
        os._exit(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

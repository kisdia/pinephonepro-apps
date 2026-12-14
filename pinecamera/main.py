"""CLI entry point for PineCamera."""

from __future__ import annotations

import faulthandler
import os
import signal
import sys

# Silence noisy libcamera subdevice warnings while keeping critical errors visible
os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:ERROR")

_CRASH_LOG_FH = None
try:
    _cache_dir = os.path.join(
        os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
        "pinecamera",
    )
    os.makedirs(_cache_dir, exist_ok=True)
    _CRASH_LOG_FH = open(os.path.join(_cache_dir, "crash.log"), "a", encoding="utf-8")
    faulthandler.enable(file=_CRASH_LOG_FH, all_threads=True)
except Exception:
    try:
        faulthandler.enable(all_threads=True)
    except Exception:
        pass

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

from . import APP_NAME
from .ui import PineCameraApp


def main(argv: list[str] | None = None) -> int:
    GLib.set_prgname("pinecamera")
    GLib.set_application_name(APP_NAME)
    app = PineCameraApp()

    def _handle_signal(*_args) -> bool:
        win = app.get_active_window()
        if win is not None and hasattr(win, "_cleanup"):
            try:
                win._cleanup()
            except Exception:
                pass
        app.quit()
        return GLib.SOURCE_REMOVE

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _handle_signal)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""PineClock entrypoint configuring WebGL safely, crash logging, and clean signal shutdown."""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
import traceback
from pathlib import Path

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib


def _setup_crash_logging() -> None:
    cache_dir = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "pineclock"
    cache_dir.mkdir(parents=True, exist_ok=True)
    fh = open(cache_dir / "crash.log", "a", encoding="utf-8")
    try:
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        pass

    def excepthook(exc_type, exc_val, exc_tb) -> None:
        traceback.print_exception(exc_type, exc_val, exc_tb, file=fh)
        fh.flush()
        sys.__excepthook__(exc_type, exc_val, exc_tb)

    sys.excepthook = excepthook


def main(argv: list[str] | None = None) -> int:
    # Ensure Panfrost WebGL + DMA-BUF stays enabled for globe.gl
    os.environ.setdefault("GDK_BACKEND", "wayland,x11")
    _setup_crash_logging()

    from .ui import PineClockApp

    app = PineClockApp()

    def on_sig(*_args) -> bool:
        app.quit_cleanly()
        return False

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, on_sig)
        except Exception:
            pass

    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

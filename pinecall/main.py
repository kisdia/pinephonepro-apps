"""Entry point for PineCall UI and background screening/mission daemon."""

from __future__ import annotations

import argparse
import os
import signal
import sys

# Ensure Wayland/GPU compatibility cleanly on PinePhone Pro
os.environ.setdefault("GDK_BACKEND", "wayland,x11")


def _run_daemon() -> int:
    from gi.repository import GLib

    from .call_controller import CallController
    from .config import PineCallConfig
    from .db import PineCallDB

    cfg = PineCallConfig.load()
    db = PineCallDB()
    controller = CallController(db=db, config=cfg)
    loop = GLib.MainLoop()

    def handle_sig(_signum, _frame):
        controller.cleanup()
        loop.quit()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)
    try:
        loop.run()
    finally:
        controller.cleanup()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PineCall — AI Phone Call Screening & Mission Agent")
    parser.add_argument("--daemon", action="store_true", help="Run background call screening & mission scheduler daemon")
    args, unknown = parser.parse_known_args(argv)

    if args.daemon:
        return _run_daemon()

    from .ui import PineCallApp

    app = PineCallApp()
    return app.run([sys.argv[0], *unknown])


if __name__ == "__main__":
    raise SystemExit(main())

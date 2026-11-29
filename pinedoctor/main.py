"""CLI entrypoint for PineDoctor."""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
import threading
import traceback
from datetime import datetime

from .ui import PineDoctorApp

_CRASH_LOG_FH = None


def _setup_crash_logging() -> None:
    global _CRASH_LOG_FH
    try:
        cache_dir = os.path.join(
            os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
            "pinedoctor",
        )
        os.makedirs(cache_dir, exist_ok=True)
        fh = open(os.path.join(cache_dir, "crash.log"), "a", encoding="utf-8")
        fh.write(f"\n--- PineDoctor start {datetime.now().isoformat()} pid={os.getpid()} ---\n")
        fh.flush()
        _CRASH_LOG_FH = fh
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        try:
            faulthandler.enable(all_threads=True)
        except Exception:
            pass

    def _log_exc(exc_type, exc_val, exc_tb) -> None:
        msg = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        sys.stderr.write(msg)
        if _CRASH_LOG_FH is not None:
            try:
                _CRASH_LOG_FH.write(msg)
                _CRASH_LOG_FH.flush()
            except Exception:
                pass

    sys.excepthook = _log_exc
    if hasattr(threading, "excepthook"):
        threading.excepthook = lambda args: _log_exc(args.exc_type, args.exc_value, args.exc_traceback)


def main(argv: list[str] | None = None) -> int:
    _setup_crash_logging()
    app = PineDoctorApp()

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

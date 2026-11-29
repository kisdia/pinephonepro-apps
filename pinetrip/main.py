"""Entrypoint for PineTrip."""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
from pathlib import Path

_CRASH_LOG_HANDLE = None


def _enable_faulthandler() -> None:
    global _CRASH_LOG_HANDLE
    try:
        cache_dir = Path(os.environ.get("PINETRIP_CACHE_DIR") or (Path.home() / ".cache" / "pinetrip"))
        cache_dir.mkdir(parents=True, exist_ok=True)
        _CRASH_LOG_HANDLE = open(cache_dir / "crash.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
    except Exception:
        try:
            faulthandler.enable(all_threads=True)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    # Avoid RK3399 Panfrost + wlroots/phoc DMA-BUF compositor crashes in WebKitGTK 6.0
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    os.environ.setdefault("GDK_BACKEND", "wayland,x11")
    _enable_faulthandler()

    from .app import PineTripApp

    app = PineTripApp()

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

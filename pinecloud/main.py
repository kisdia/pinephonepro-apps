"""Entrypoints for PineCloud (Nextcloud) and PineTalk (Nextcloud Talk)."""

from __future__ import annotations

import os
import signal
import sys


def _run(mode: str, argv: list[str] | None = None) -> int:
    # Avoid RK3399 Panfrost + wlroots/phoc DMA-BUF compositor crashes in WebKitGTK 6.0
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

    from .app import PineCloudApp

    app = PineCloudApp(mode=mode)

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


def main_nextcloud(argv: list[str] | None = None) -> int:
    return _run("nextcloud", argv)


def main_talk(argv: list[str] | None = None) -> int:
    return _run("talk", argv)


if __name__ == "__main__":
    chosen = "nextcloud"
    args = list(sys.argv)
    if len(args) > 1 and args[1] in ("nextcloud", "talk"):
        chosen = args.pop(1)
    raise SystemExit(_run(chosen, args))

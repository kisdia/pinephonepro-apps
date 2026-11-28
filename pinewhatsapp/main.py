"""Entrypoint for PineWhatsApp."""

from __future__ import annotations

import os
import signal
import sys


def main(argv: list[str] | None = None) -> int:
    # Avoid RK3399 Panfrost + wlroots/phoc DMA-BUF compositor crashes in WebKitGTK 6.0
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    os.environ.setdefault("GDK_BACKEND", "wayland,x11")

    from .app import PineWhatsAppApp

    app = PineWhatsAppApp()

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

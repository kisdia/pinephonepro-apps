"""Entrypoint for PineNet (WireGuard VPN & Cellular Hotspot)."""

from __future__ import annotations

import signal
import sys

from .app import PineNetApp


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv)
    tab = "wireguard"
    if len(args) > 1 and args[1] in ("wireguard", "hotspot"):
        tab = args.pop(1)

    app = PineNetApp(initial_tab=tab)

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())

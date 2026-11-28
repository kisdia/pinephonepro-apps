"""CLI entrypoint for PineTube."""

from __future__ import annotations

import signal
import sys

from .ui import PineTubeApp


def main(argv: list[str] | None = None) -> int:
    app = PineTubeApp()

    def _handle_signal(_signum, _frame):
        app.quit_cleanly()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

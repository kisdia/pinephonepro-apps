"""Entry point for PineCal."""

from __future__ import annotations

import os
import sys

from .ui import PineCalApplication


def main() -> int:
    os.environ.setdefault("GDK_BACKEND", "wayland,x11")
    app = PineCalApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

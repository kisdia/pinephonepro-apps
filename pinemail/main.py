"""Entry point for PineMail."""

from __future__ import annotations

import os
import sys

from .ui import PineMailApplication


def main() -> int:
    os.environ.setdefault("GDK_BACKEND", "wayland,x11")
    app = PineMailApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

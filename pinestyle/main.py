"""Entry point for PineStyle."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("GDK_BACKEND", "wayland,x11")


def main(argv=None) -> int:
    from .ui import PineStyleApp

    app = PineStyleApp()
    return app.run([sys.argv[0], *(argv if argv is not None else sys.argv[1:])])


if __name__ == "__main__":
    raise SystemExit(main())

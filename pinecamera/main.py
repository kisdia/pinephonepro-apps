"""CLI entry point for PineCamera."""

from __future__ import annotations

import os
import sys

# Silence noisy libcamera subdevice warnings while keeping critical errors visible
os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:ERROR")

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

from . import APP_NAME
from .ui import PineCameraApp


def main(argv: list[str] | None = None) -> int:
    GLib.set_prgname("pinecamera")
    GLib.set_application_name(APP_NAME)
    app = PineCameraApp()
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""PineDocs: fast offline PinePhone Pro documentation browser and full-text search app."""

from __future__ import annotations

APP_ID = "org.pinephone.PineDocs"
APP_NAME = "PineDocs"
APP_VERSION = "1.0"
BUNDLE_VERSION = 1

CATEGORIES = [
    ("all", "All"),
    ("pine64_full", "Pine64 Full"),
    ("wiki_modem", "Wiki & Modem"),
    ("mobian", "Mobian"),
    ("kernel", "Kernel Build"),
    ("drivers", "Drivers"),
    ("firmware", "Firmware"),
    ("bootloaders", "Bootloaders"),
    ("saved", "Saved"),
]

CATEGORY_LABELS = dict(CATEGORIES)

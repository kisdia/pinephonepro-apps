"""PineNav — OpenStreetMap GPS Navigation with Offline Maps for PinePhone Pro."""

from __future__ import annotations

from pathlib import Path

APP_ID = "org.pinephone.PineNav"
APP_NAME = "PineNav"
APP_VERSION = "1.0.0"
USER_AGENT = "PineNav/1.0 (PinePhone Pro Linux; OpenStreetMap)"

DATA_DIR = Path.home() / ".local" / "share" / "pinenav"
TILE_DB_PATH = DATA_DIR / "tiles.db"
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

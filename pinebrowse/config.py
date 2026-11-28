"""Configuration and bookmark storage for PineBrowse."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_BOOKMARKS: List[Dict[str, str]] = [
    {"title": "DuckDuckGo", "url": "https://duckduckgo.com/"},
    {"title": "Wikipedia", "url": "https://en.m.wikipedia.org/"},
    {"title": "Mobian Wiki", "url": "https://wiki.mobian-project.org/"},
    {"title": "OpenStreetMap", "url": "https://www.openstreetmap.org/"},
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "zoom_level": 1.0,
    "adblock_enabled": True,
    "desktop_mode": False,
    "bookmarks": DEFAULT_BOOKMARKS,
}


def get_config_dir() -> Path:
    """Return PineBrowse configuration directory (overridable for tests)."""
    override = os.environ.get("PINEBROWSE_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinebrowse"


def get_data_dir() -> Path:
    """Return PineBrowse data directory (overridable for tests)."""
    override = os.environ.get("PINEBROWSE_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "pinebrowse"


def get_cache_dir() -> Path:
    """Return PineBrowse cache directory (overridable for tests)."""
    override = os.environ.get("PINEBROWSE_CACHE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "pinebrowse"


def _config_file() -> Path:
    return get_config_dir() / "config.json"


def load_config() -> Dict[str, Any]:
    """Load PineBrowse configuration merged with defaults."""
    cfg = {
        "zoom_level": DEFAULT_CONFIG["zoom_level"],
        "adblock_enabled": DEFAULT_CONFIG["adblock_enabled"],
        "desktop_mode": DEFAULT_CONFIG["desktop_mode"],
        "bookmarks": [dict(b) for b in DEFAULT_BOOKMARKS],
    }
    path = _config_file()
    if not path.exists():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "zoom_level" in raw:
                cfg["zoom_level"] = float(raw["zoom_level"])
            if "adblock_enabled" in raw:
                cfg["adblock_enabled"] = bool(raw["adblock_enabled"])
            if "desktop_mode" in raw:
                cfg["desktop_mode"] = bool(raw["desktop_mode"])
            if isinstance(raw.get("bookmarks"), list):
                cfg["bookmarks"] = [
                    {"title": str(b.get("title") or b.get("url")), "url": str(b["url"])}
                    for b in raw["bookmarks"]
                    if isinstance(b, dict) and b.get("url")
                ]
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    """Persist PineBrowse settings with mode 0600 permissions."""
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    path = _config_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)

"""Configuration persistence for PineTrip."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "zoom_level": 1.0,
    "home_url": "https://www.trip.com/",
    "allow_geolocation": False,
    "last_region_origin": "",
}


def get_config_dir() -> Path:
    """Return PineTrip configuration directory (overridable for tests)."""
    override = os.environ.get("PINETRIP_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinetrip"


def get_data_dir() -> Path:
    """Return PineTrip data directory (overridable for tests)."""
    override = os.environ.get("PINETRIP_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "pinetrip"


def get_cache_dir() -> Path:
    """Return PineTrip cache directory (overridable for tests)."""
    override = os.environ.get("PINETRIP_CACHE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "pinetrip"


def _config_file() -> Path:
    return get_config_dir() / "config.json"


def load_config() -> Dict[str, Any]:
    """Load PineTrip settings merged with defaults."""
    cfg = dict(DEFAULT_CONFIG)
    path = _config_file()
    if not path.exists():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg.update(raw)
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    """Persist PineTrip settings atomically with mode 0600 permissions."""
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    path = _config_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)

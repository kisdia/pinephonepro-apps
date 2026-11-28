"""Configuration persistence for PineWhatsApp."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "zoom_level": 0.85,
    "mobile_fit": True,
    "allow_microphone": False,
    "allow_camera": False,
}


def get_config_dir() -> Path:
    """Return PineWhatsApp configuration directory (overridable for tests)."""
    override = os.environ.get("PINEWHATSAPP_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinewhatsapp"


def get_data_dir() -> Path:
    """Return PineWhatsApp data directory (overridable for tests)."""
    override = os.environ.get("PINEWHATSAPP_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "pinewhatsapp"


def get_cache_dir() -> Path:
    """Return PineWhatsApp cache directory (overridable for tests)."""
    override = os.environ.get("PINEWHATSAPP_CACHE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "pinewhatsapp"


def _config_file() -> Path:
    return get_config_dir() / "config.json"


def load_config() -> Dict[str, Any]:
    """Load PineWhatsApp settings merged with defaults."""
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
    """Persist PineWhatsApp settings with mode 0600 permissions."""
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

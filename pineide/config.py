"""Configuration persistence for PineIDE (root password is NEVER saved to disk)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "pineide"
CONFIG_FILE = CONFIG_DIR / "config.json"

AVAILABLE_MODELS = [
    ("gemini-3.5-flash-lite", "3.5 Lite"),
    ("gemini-3.8-flash", "3.8 Flash"),
    ("gemini-3.5-flash", "3.5 Flash"),
    ("gemini-flash-latest", "Flash Latest"),
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "api_key": "",
    "model": "gemini-3.5-flash-lite",
    "workspace": "/home/mobian",
    "confirm_sudo": True,
    "voice_auto_send": True,
    "include_open_file": True,
}


def load_config() -> Dict[str, Any]:
    """Load persisted settings merged with defaults (root password is never persisted)."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, default_val in DEFAULT_CONFIG.items():
                    if key in data:
                        if isinstance(default_val, bool):
                            cfg[key] = bool(data[key])
                        else:
                            cfg[key] = str(data[key])
    except Exception:
        pass
    if not os.path.isdir(cfg.get("workspace") or ""):
        cfg["workspace"] = str(Path.home())
    if cfg.get("model") not in {m[0] for m in AVAILABLE_MODELS}:
        cfg["model"] = DEFAULT_CONFIG["model"]
    return cfg


def get_effective_api_key(cfg: Dict[str, Any]) -> str:
    return (cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()


def save_config(cfg: Dict[str, Any]) -> None:
    """Persist settings safely with 0600 permissions (never saves sudo password)."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    merged = {key: cfg.get(key, val) for key, val in DEFAULT_CONFIG.items()}
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_FILE)

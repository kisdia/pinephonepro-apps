"""Configuration persistence for PineIDE (root password is NEVER saved to disk)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

_XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
CONFIG_DIR = _XDG_CONFIG_HOME / "pineide"
CONFIG_FILE = CONFIG_DIR / "config.json"
MAX_SAVED_MESSAGES = 200
MAX_HISTORY_TURNS = 20

AVAILABLE_MODELS = [
    ("gemini-4-neon", "4 Neon"),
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


def get_config_dir() -> Path:
    """Return PineIDE configuration directory (overridable via PINEIDE_CONFIG_DIR)."""
    override = os.environ.get("PINEIDE_CONFIG_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "pineide"


def _config_file() -> Path:
    return get_config_dir() / "config.json"


def get_conversation_file() -> Path:
    """Return path to the persisted last conversation JSON file."""
    return get_config_dir() / "last_conversation.json"


def _write_private_json(path: Path, payload: Any) -> None:
    cfg_dir = path.parent
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_config() -> Dict[str, Any]:
    """Load persisted settings merged with defaults (root password is never persisted)."""
    cfg = dict(DEFAULT_CONFIG)
    cfg_file = _config_file()
    try:
        if cfg_file.exists():
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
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
    merged = {key: cfg.get(key, val) for key, val in DEFAULT_CONFIG.items()}
    _write_private_json(_config_file(), merged)


def sanitize_history(raw_history: Any) -> List[Dict[str, Any]]:
    """Normalize persisted Gemini API history entries (text-only parts, valid role order)."""
    if not isinstance(raw_history, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for entry in raw_history:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or "").strip()
        if role not in ("user", "model"):
            continue
        raw_parts = entry.get("parts")
        if not isinstance(raw_parts, list):
            continue
        parts: List[Dict[str, str]] = []
        for part in raw_parts:
            if isinstance(part, dict) and "text" in part:
                txt = str(part.get("text") or "")
                if txt:
                    parts.append({"text": txt})
        if parts:
            cleaned.append({"role": role, "parts": parts})
    if len(cleaned) > MAX_HISTORY_TURNS:
        cleaned = cleaned[-MAX_HISTORY_TURNS:]
    while cleaned and cleaned[0].get("role") != "user":
        cleaned.pop(0)
    return cleaned


def sanitize_messages(raw_messages: Any) -> List[Dict[str, Any]]:
    """Normalize saved UI chat messages (role, text, badges, tool_logs)."""
    if not isinstance(raw_messages, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        if role not in ("user", "model"):
            continue
        text = str(item.get("text") or "")
        badges_raw = item.get("badges")
        badges = [str(b) for b in badges_raw if str(b).strip()] if isinstance(badges_raw, list) else []
        logs_raw = item.get("tool_logs")
        tool_logs = [str(l) for l in logs_raw if str(l).strip()] if isinstance(logs_raw, list) else []
        if text or badges or tool_logs:
            cleaned.append(
                {
                    "role": role,
                    "text": text,
                    "badges": badges,
                    "tool_logs": tool_logs,
                }
            )
    if len(cleaned) > MAX_SAVED_MESSAGES:
        cleaned = cleaned[-MAX_SAVED_MESSAGES:]
    return cleaned


def load_conversation() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load last saved UI messages and Gemini API history, or ([], []) if absent/invalid."""
    conv_file = get_conversation_file()
    try:
        if not conv_file.exists():
            return [], []
        data = json.loads(conv_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return [], []
        messages = sanitize_messages(data.get("messages"))
        history = sanitize_history(data.get("history"))
        return messages, history
    except Exception:
        return [], []


def save_conversation(messages: List[Dict[str, Any]], history: List[Dict[str, Any]]) -> None:
    """Persist chat transcript and Gemini API history atomically with 0600 permissions."""
    payload = {
        "messages": sanitize_messages(messages),
        "history": sanitize_history(history),
    }
    _write_private_json(get_conversation_file(), payload)


def clear_conversation() -> None:
    """Remove saved conversation file (invoked only when user explicitly clears chat)."""
    try:
        get_conversation_file().unlink()
    except FileNotFoundError:
        pass

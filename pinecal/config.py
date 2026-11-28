"""Configuration persistence and Nextcloud server inheritance for PineCal."""

from __future__ import annotations

import json
import os
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List


def get_config_dir() -> Path:
    """Return PineCal config directory (overridable via PINECAL_CONFIG_DIR)."""
    override = os.environ.get("PINECAL_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinecal"


def get_data_dir() -> Path:
    """Return PineCal data directory (overridable via PINECAL_DATA_DIR)."""
    override = os.environ.get("PINECAL_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "pinecal"


def _pinecloud_config_path() -> Path:
    override = os.environ.get("PINECLOUD_CONFIG_FILE")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinecloud" / "config.json"


def read_pinecloud_server_url() -> str:
    """Read the server URL previously configured in PineCloud if present."""
    pc_path = _pinecloud_config_path()
    if not pc_path.exists():
        return ""
    try:
        data = json.loads(pc_path.read_text(encoding="utf-8"))
        return str(data.get("server_url") or "").strip()
    except (OSError, json.JSONDecodeError):
        return ""


def normalize_server_url(raw: str) -> str:
    """Normalize a Nextcloud server URL to scheme://host[:port][/subpath]."""
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    parsed = urllib.parse.urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Server URL must start with https:// or http:// and include a host.")
    path = parsed.path or ""
    for suffix in (
        "/remote.php/dav",
        "/index.php/apps/calendar",
        "/apps/calendar",
        "/index.php/apps/files",
        "/apps/files",
        "/index.php/login",
        "/login",
    ):
        clean = path.rstrip("/")
        if clean.endswith(suffix):
            path = clean[: -len(suffix)]
            break
    path = path.rstrip("/")
    return urllib.parse.urlunsplit((scheme, parsed.netloc, path, "", ""))


@dataclass
class CalDAVConfig:
    """CalDAV connection settings for Nextcloud."""

    server_url: str = ""
    username: str = ""
    password: str = ""
    default_calendar_href: str = ""
    disabled_calendars: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "CalDAVConfig":
        return cls(
            server_url=str(raw.get("server_url") or ""),
            username=str(raw.get("username") or ""),
            password=str(raw.get("password") or ""),
            default_calendar_href=str(raw.get("default_calendar_href") or ""),
            disabled_calendars=list(raw.get("disabled_calendars") or []),
        )


def _config_file() -> Path:
    return get_config_dir() / "config.json"


def load_config() -> CalDAVConfig:
    """Load PineCal configuration, pre-filling Nextcloud URL from PineCloud if empty."""
    path = _config_file()
    cfg = CalDAVConfig()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = CalDAVConfig.from_dict(data)
        except (OSError, json.JSONDecodeError):
            pass
    if not cfg.server_url:
        inherited = read_pinecloud_server_url()
        if inherited:
            cfg.server_url = inherited
    return cfg


def save_config(cfg: CalDAVConfig) -> None:
    """Persist PineCal configuration with mode 0600 permissions."""
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    path = _config_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cfg), indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)

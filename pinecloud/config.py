"""Shared configuration and URL helpers for PineCloud (Nextcloud & Nextcloud Talk)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import ssl
from pathlib import Path
from typing import Any, Dict, Tuple


CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "pinecloud"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "server_url": "",
    "talk_server_url": "",
    "allow_insecure_tls": False,
    "trusted_hosts": [],
    "allowed_media_origins": [],
    "zoom_nextcloud": 1.0,
    "zoom_talk": 1.0,
    "keep_awake_in_calls": True,
}


def load_config() -> Dict[str, Any]:
    """Load persisted configuration merged with defaults."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, default_val in DEFAULT_CONFIG.items():
                    if key in data:
                        if isinstance(default_val, list) and isinstance(data[key], list):
                            cfg[key] = list(dict.fromkeys(str(x) for x in data[key] if x))
                        elif isinstance(default_val, bool):
                            cfg[key] = bool(data[key])
                        elif isinstance(default_val, float):
                            try:
                                cfg[key] = float(data[key])
                            except (TypeError, ValueError):
                                pass
                        elif isinstance(default_val, str):
                            cfg[key] = str(data[key])
    except Exception:
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    """Persist configuration safely with restrictive permissions."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    tmp_path = CONFIG_FILE.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    tmp_path.replace(CONFIG_FILE)


def normalize_server_url(raw: str) -> str:
    """Normalize a user-provided Nextcloud server URL.

    Adds https:// when no scheme is provided, trims whitespace and trailing slashes,
    and ensures a valid http/https scheme with a non-empty hostname.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("Please enter your Nextcloud server URL.")
    if "://" not in text:
        text = "https://" + text
    parsed = urllib.parse.urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("URL must use https:// or http://.")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("Server hostname cannot be empty.")

    path = parsed.path or ""
    # Strip trailing Nextcloud app routes if the user pasted a full browser URL
    for suffix in (
        "/index.php/apps/files",
        "/index.php/apps/spreed",
        "/index.php/apps/dashboard",
        "/apps/files",
        "/apps/spreed",
        "/apps/dashboard",
        "/index.php/login",
        "/login",
    ):
        clean_path = path.rstrip("/")
        if clean_path.endswith(suffix):
            path = clean_path[: -len(suffix)]
            break
    path = path.rstrip("/")
    return urllib.parse.urlunsplit((scheme, parsed.netloc, path, "", ""))


def build_target_url(base_url: str, default_path: str) -> str:
    """Join a normalized Nextcloud base URL and app path cleanly."""
    clean_base = base_url.rstrip("/")
    clean_path = "/" + default_path.lstrip("/")
    return f"{clean_base}{clean_path}"


def probe_nextcloud_status(
    url: str,
    verify_tls: bool = True,
    timeout: float = 6.0,
) -> Tuple[bool, str]:
    """Check <url>/status.php for Nextcloud reachability and version."""
    target = url.rstrip("/") + "/status.php"
    ctx = None if verify_tls else ssl._create_unverified_context()
    req = urllib.request.Request(
        target,
        headers={"User-Agent": "PineCloud/1.0 (Linux Mobile)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read(32768).decode("utf-8", errors="replace")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return True, "Reachable (HTTP OK)"
        if isinstance(payload, dict) and payload.get("installed"):
            ver = payload.get("versionstring") or payload.get("version") or ""
            product = payload.get("productname") or "Nextcloud"
            if ver:
                return True, f"{product} {ver}"
            return True, f"{product} reachable"
        return True, "Server responded"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, str(exc)

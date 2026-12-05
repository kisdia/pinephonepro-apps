"""Wallpaper, color scheme, icon theme & scaling helpers via GNOME/Phosh GSettings."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Optional

from gi.repository import Gio

log = logging.getLogger(__name__)

BG_SCHEMA = "org.gnome.desktop.background"
SAVER_SCHEMA = "org.gnome.desktop.screensaver"
IFACE_SCHEMA = "org.gnome.desktop.interface"


def _open_settings(schema: str) -> Optional[Gio.Settings]:
    try:
        src = Gio.SettingsSchemaSource.get_default()
        if src is not None and src.lookup(schema, True) is not None:
            return Gio.Settings.new(schema)
    except Exception as exc:
        log.debug("Settings schema %s unavailable: %s", schema, exc)
    return None


def list_wallpapers() -> List[Path]:
    """List wallpapers from ~/Pictures/Wallpapers and repo wallpapers/ deduplicated by name."""
    dirs = [
        Path(os.environ.get("XDG_PICTURES_DIR") or (Path.home() / "Pictures")) / "Wallpapers",
        Path("/home/mobian/pinephonepro-apps/wallpapers"),
    ]
    seen: dict[str, Path] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and p.name not in seen:
                seen[p.name] = p
    return list(seen.values())


def get_active_wallpaper() -> str:
    s = _open_settings(BG_SCHEMA)
    if s is None:
        return ""
    uri = s.get_string("picture-uri")
    return uri.removeprefix("file://")


def set_wallpaper(image_path: Path) -> bool:
    uri = f"file://{image_path}"
    ok = False
    bg = _open_settings(BG_SCHEMA)
    if bg is not None:
        bg.set_string("picture-uri", uri)
        bg.set_string("picture-uri-dark", uri)
        bg.set_string("picture-options", "zoom")
        ok = True
    sv = _open_settings(SAVER_SCHEMA)
    if sv is not None:
        sv.set_string("picture-uri", uri)
        sv.set_string("picture-options", "zoom")
    return ok


def get_color_scheme() -> str:
    s = _open_settings(IFACE_SCHEMA)
    return s.get_string("color-scheme") if s else "default"


def set_color_scheme(scheme: str) -> bool:
    if scheme not in ("default", "prefer-dark", "prefer-light"):
        return False
    s = _open_settings(IFACE_SCHEMA)
    if s is None:
        return False
    return bool(s.set_string("color-scheme", scheme))


def list_icon_themes() -> List[str]:
    themes: set[str] = set()
    for base in (Path("/usr/share/icons"), Path.home() / ".local" / "share" / "icons"):
        if not base.is_dir():
            continue
        for sub in base.iterdir():
            if sub.is_dir() and (sub / "index.theme").exists() and sub.name not in ("default", "locolor"):
                themes.add(sub.name)
    return sorted(themes) or ["Adwaita", "hicolor"]


def get_icon_theme() -> str:
    s = _open_settings(IFACE_SCHEMA)
    return s.get_string("icon-theme") if s else "Adwaita"


def set_icon_theme(theme_name: str) -> bool:
    s = _open_settings(IFACE_SCHEMA)
    if s is None:
        return False
    return bool(s.set_string("icon-theme", theme_name))


def get_text_scale() -> float:
    s = _open_settings(IFACE_SCHEMA)
    return float(s.get_double("text-scaling-factor")) if s else 1.0


def set_text_scale(factor: float) -> bool:
    s = _open_settings(IFACE_SCHEMA)
    if s is None:
        return False
    clamped = max(0.80, min(1.50, float(factor)))
    return bool(s.set_double("text-scaling-factor", round(clamped, 2)))

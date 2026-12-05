"""Phosh favorites management (sm.puri.phosh) & desktop application catalog."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from gi.repository import Gio

log = logging.getLogger(__name__)

PHOSH_SCHEMA = "sm.puri.phosh"
FAVORITES_KEY = "favorites"


def default_user_apps_dir() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return data_home / "applications"


def default_system_apps_dirs() -> List[Path]:
    dirs = [
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
    ]
    return [d for d in dirs if d.is_dir()]


@dataclass
class DesktopApp:
    desktop_id: str
    name: str
    icon: str
    desktop_path: Path
    is_user_override: bool = False
    is_custom_icon: bool = False
    is_favorite: bool = False
    no_display: bool = False
    comment: str = ""


def parse_desktop_entry(path: Path) -> Dict[str, str]:
    """Read key=value pairs from the [Desktop Entry] group cleanly."""
    props: Dict[str, str] = {}
    in_entry = False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return props

    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            if in_entry:
                break
            in_entry = s == "[Desktop Entry]"
            continue
        if in_entry and "=" in s:
            key, val = s.split("=", 1)
            props.setdefault(key.strip(), val.strip())
    return props


class DesktopCatalog:
    """Scans user & system .desktop directories preserving user overrides."""

    def __init__(
        self,
        *,
        user_apps_dir: Optional[Path] = None,
        system_apps_dirs: Optional[Sequence[Path]] = None,
    ) -> None:
        self.user_apps_dir = user_apps_dir or default_user_apps_dir()
        self.system_apps_dirs = (
            list(system_apps_dirs) if system_apps_dirs is not None else default_system_apps_dirs()
        )

    def scan(
        self,
        *,
        favorites: Optional[Sequence[str]] = None,
        custom_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, DesktopApp]:
        fav_set = set(favorites or [])
        custom_set = set(custom_ids or [])
        found: Dict[str, DesktopApp] = {}

        # Scan system dirs first, then user dir so user overrides win naturally
        scan_order: List[tuple[Path, bool]] = [(d, False) for d in self.system_apps_dirs] + [
            (self.user_apps_dir, True)
        ]
        for root, is_user in scan_order:
            if not root.is_dir():
                continue
            for p in sorted(root.glob("*.desktop")):
                did = p.name
                props = parse_desktop_entry(p)
                if not props:
                    continue
                if props.get("Type", "Application") != "Application":
                    continue
                hidden = props.get("Hidden", "").lower() == "true"
                no_disp = props.get("NoDisplay", "").lower() == "true"
                if hidden:
                    found.pop(did, None)
                    continue
                name = props.get("Name") or did.removesuffix(".desktop")
                icon = props.get("Icon", "application-x-executable")
                found[did] = DesktopApp(
                    desktop_id=did,
                    name=name,
                    icon=icon,
                    desktop_path=p,
                    is_user_override=is_user,
                    is_custom_icon=(did in custom_set),
                    is_favorite=(did in fav_set),
                    no_display=no_disp,
                    comment=props.get("Comment", ""),
                )
        return found

    def list_visible_apps(
        self,
        *,
        favorites: Optional[Sequence[str]] = None,
        custom_ids: Optional[Sequence[str]] = None,
    ) -> List[DesktopApp]:
        apps = self.scan(favorites=favorites, custom_ids=custom_ids)
        visible = [a for a in apps.values() if (not a.no_display or a.is_favorite)]
        visible.sort(key=lambda a: (0 if a.is_favorite else 1, a.name.lower()))
        return visible


class FavoritesManager:
    """Manages Phosh home-screen favorite apps with live GSettings sync and Undo."""

    def __init__(
        self,
        *,
        getter: Optional[Callable[[], List[str]]] = None,
        setter: Optional[Callable[[List[str]], bool]] = None,
    ) -> None:
        self._settings: Optional[Gio.Settings] = None
        if getter is None or setter is None:
            try:
                src = Gio.SettingsSchemaSource.get_default()
                if src is not None and src.lookup(PHOSH_SCHEMA, True) is not None:
                    self._settings = Gio.Settings.new(PHOSH_SCHEMA)
            except Exception as exc:
                log.debug("Could not open GSettings %s: %s", PHOSH_SCHEMA, exc)
                self._settings = None

        self._getter = getter or self._gsettings_get
        self._setter = setter or self._gsettings_set
        self._undo_stack: List[List[str]] = []

    def _gsettings_get(self) -> List[str]:
        if self._settings is None:
            return []
        return list(self._settings.get_strv(FAVORITES_KEY))

    def _gsettings_set(self, items: List[str]) -> bool:
        if self._settings is None:
            return False
        return bool(self._settings.set_strv(FAVORITES_KEY, list(items)))

    def get_favorites(self) -> List[str]:
        return list(self._getter())

    def _commit(self, old: List[str], new: List[str]) -> List[str]:
        if new == old:
            return new
        self._undo_stack.append(list(old))
        if len(self._undo_stack) > 40:
            self._undo_stack.pop(0)
        self._setter(new)
        return list(new)

    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    def undo(self) -> List[str]:
        if not self._undo_stack:
            return self.get_favorites()
        prev = self._undo_stack.pop()
        self._setter(prev)
        return list(prev)

    def move_up(self, desktop_id: str) -> List[str]:
        cur = self.get_favorites()
        if desktop_id not in cur:
            return cur
        idx = cur.index(desktop_id)
        if idx == 0:
            return cur
        nxt = list(cur)
        nxt[idx - 1], nxt[idx] = nxt[idx], nxt[idx - 1]
        return self._commit(cur, nxt)

    def move_down(self, desktop_id: str) -> List[str]:
        cur = self.get_favorites()
        if desktop_id not in cur:
            return cur
        idx = cur.index(desktop_id)
        if idx >= len(cur) - 1:
            return cur
        nxt = list(cur)
        nxt[idx], nxt[idx + 1] = nxt[idx + 1], nxt[idx]
        return self._commit(cur, nxt)

    def move_to_index(self, desktop_id: str, new_index: int) -> List[str]:
        cur = self.get_favorites()
        if desktop_id not in cur:
            return cur
        nxt = [x for x in cur if x != desktop_id]
        if new_index < 0:
            clamped = len(nxt)
        else:
            clamped = max(0, min(len(nxt), new_index))
        nxt.insert(clamped, desktop_id)
        return self._commit(cur, nxt)

    def add_favorite(self, desktop_id: str) -> List[str]:
        cur = self.get_favorites()
        if desktop_id in cur:
            return cur
        nxt = [*cur, desktop_id]
        return self._commit(cur, nxt)

    def remove_favorite(self, desktop_id: str) -> List[str]:
        cur = self.get_favorites()
        if desktop_id not in cur:
            return cur
        nxt = [x for x in cur if x != desktop_id]
        return self._commit(cur, nxt)

    def sort_alpha(self, name_lookup: Dict[str, str]) -> List[str]:
        cur = self.get_favorites()
        nxt = sorted(cur, key=lambda did: name_lookup.get(did, did).lower())
        return self._commit(cur, nxt)

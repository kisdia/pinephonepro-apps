"""App icon customization, custom SVG Icon Studio generator & safe reset manager."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# Curated 24x24 viewport vector paths scaled inside a 128x128 badge
ICON_GLYPHS: Dict[str, Tuple[str, str]] = {
    "phone": ("Phone", "M6.6 10.8a15.1 15.1 0 006.6 6.6l2.2-2.2a1 1 0 011-.24 11.4 11.4 0 003.6.57 1 1 0 011 1V20a1 1 0 01-1 1A17 17 0 013 4a1 1 0 011-1h3.5a1 1 0 011 1 11.4 11.4 0 00.57 3.6 1 1 0 01-.25 1z"),
    "chat": ("Chat", "M4 4h16a2 2 0 012 2v10a2 2 0 01-2 2H8l-4 4V6a2 2 0 012-2z"),
    "mail": ("Mail", "M4 5h16a2 2 0 012 2v10a2 2 0 01-2 2H4a2 2 0 01-2-2V7a2 2 0 012-2zm8 7l8-5H4l8 5z"),
    "camera": ("Camera", "M9 4l-1.8 2H4a2 2 0 00-2 2v10a2 2 0 002 2h16a2 2 0 002-2V8a2 2 0 00-2-2h-3.2L15 4H9zm3 13a4 4 0 110-8 4 4 0 010 8z"),
    "map": ("Map Pin", "M12 2a7 7 0 00-7 7c0 5.25 7 13 7 13s7-7.75 7-13a7 7 0 00-7-7zm0 9.5A2.5 2.5 0 1112 6a2.5 2.5 0 010 5.5z"),
    "globe": ("Browser", "M12 2a10 10 0 100 20 10 10 0 000-20zm-1 17.9A8 8 0 014.1 13H9a15 15 0 002 6.9zm0-8.9H4.1A8 8 0 0111 4.1V11zm2-6.9A8 8 0 0119.9 11H13V4.1zm0 8.9h6.9A8 8 0 0113 19.9V13z"),
    "terminal": ("Terminal", "M4 5h16a2 2 0 012 2v10a2 2 0 01-2 2H4a2 2 0 01-2-2V7a2 2 0 012-2zm3 4l4 3-4 3 1.4 1.4L13.8 12 8.4 7.6 7 9zm6 6h5v2h-5v-2z"),
    "shield": ("Shield", "M12 2L4 5v6.1c0 5.05 3.41 9.76 8 10.9 4.59-1.14 8-5.85 8-10.9V5l-8-3z"),
    "heart": ("Heart", "M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"),
    "star": ("Star", "M12 2l2.9 6.26L22 9.27l-5 4.87L18.18 22 12 18.56 5.82 22 7 14.14 2 9.27l7.1-1.01L12 2z"),
    "bolt": ("Energy", "M13 2L4 14h6l-1 8 9-12h-6l1-8z"),
    "music": ("Music", "M12 3v10.55A4 4 0 1014 17V7h4V3h-6z"),
    "calendar": ("Calendar", "M7 2v2H5a2 2 0 00-2 2v13a2 2 0 002 2h14a2 2 0 002-2V6a2 2 0 00-2-2h-2V2h-2v2H9V2H7zm12 7H5v10h14V9z"),
    "contacts": ("Contacts", "M12 12a4 4 0 100-8 4 4 0 000 8zm0 2c-4.42 0-8 2.24-8 5v2h16v-2c0-2.76-3.58-5-8-5z"),
    "compass": ("Compass", "M12 2a10 10 0 100 20 10 10 0 000-20zm3.5 6.5l-2.1 5.6-5.6 2.1 2.1-5.6 5.6-2.1z"),
    "book": ("Notes / Book", "M6 3h11a2 2 0 012 2v14a2 2 0 01-2 2H6a2 2 0 01-2-2V5a2 2 0 012-2zm2 4v2h8V7H8zm0 4v2h8v-2H8z"),
    "wrench": ("Tools", "M21.7 19.3l-6.4-6.4a6 6 0 01-7.8-7.8l3.5 3.5 2.1-2.1L9.6 3a6 6 0 017.8 7.8l6.4 6.4-2.1 2.1z"),
    "cloud": ("Cloud", "M19.35 10.04A7.49 7.49 0 0012 4C9.11 4 6.6 5.64 5.35 8.04A5.99 5.99 0 000 14a6 6 0 006 6h13a5 5 0 00.35-9.96z"),
    "gamepad": ("Game", "M6 8h12a4 4 0 014 4v3a3 3 0 01-5.1 2.1L14.8 15H9.2l-2.1 2.1A3 3 0 012 15v-3a4 4 0 014-4zm2 2v2H6v2h2v2h2v-2h2v-2h-2v-2H8zm7.5 1a1.5 1.5 0 100 3 1.5 1.5 0 000-3z"),
    "sparkle": ("AI / Magic", "M12 2l2.1 6.4L20.5 10.5 14.1 12.6 12 19 9.9 12.6 3.5 10.5 9.9 8.4 12 2z"),
}

ICON_PALETTES: Dict[str, Tuple[str, str, str, str]] = {
    "emerald": ("Emerald", "#11998e", "#38ef7d", "#ffffff"),
    "ocean": ("Ocean Blue", "#1e3c72", "#2a9df4", "#ffffff"),
    "cyber": ("Cyber Neon", "#6a11cb", "#ff2a85", "#ffffff"),
    "sunset": ("Sunset Amber", "#ff512f", "#f09819", "#ffffff"),
    "crimson": ("Crimson", "#8e0e00", "#e52d27", "#ffffff"),
    "gold": ("Pine Gold", "#b78628", "#f9d423", "#1b1608"),
    "midnight": ("Midnight", "#141e30", "#243b55", "#7fd4ff"),
    "slate": ("Monochrome", "#2c3e50", "#4b6584", "#f5f6fa"),
}

ICON_SHAPES: Dict[str, Tuple[str, int]] = {
    "rounded": ("Rounded Square", 28),
    "squircle": ("Squircle", 42),
    "circle": ("Circle", 58),
}


def generate_custom_svg(glyph_id: str, palette_id: str, shape: str = "rounded") -> str:
    """Render a crisp 128x128 gradient app icon SVG using curated vector glyphs."""
    _, path_d = ICON_GLYPHS.get(glyph_id, ICON_GLYPHS["sparkle"])
    _, c1, c2, fg = ICON_PALETTES.get(palette_id, ICON_PALETTES["ocean"])
    _, rx = ICON_SHAPES.get(shape, ICON_SHAPES["rounded"])
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">\n'
        "  <defs>\n"
        '    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">\n'
        f'      <stop offset="0%" stop-color="{c1}"/>\n'
        f'      <stop offset="100%" stop-color="{c2}"/>\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        f'  <rect x="6" y="6" width="116" height="116" rx="{rx}" fill="url(#g)"/>\n'
        f'  <g transform="translate(28, 28) scale(3.0)">\n'
        f'    <path d="{path_d}" fill="{fg}"/>\n'
        "  </g>\n"
        "</svg>\n"
    )


def default_pinestyle_data_dir() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return data_home / "pinestyle"


def _set_desktop_icon_line(desktop_text: str, new_icon: str) -> str:
    """Update or insert Icon= inside the [Desktop Entry] section while preserving comments."""
    lines = desktop_text.splitlines(keepends=True)
    out: List[str] = []
    in_entry = False
    replaced = False
    entry_end_idx: Optional[int] = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_entry and not replaced:
                entry_end_idx = len(out)
            in_entry = stripped == "[Desktop Entry]"
            out.append(line)
            continue

        if in_entry and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key == "Icon":
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"Icon={new_icon}{newline}")
                replaced = True
                continue
        out.append(line)

    if not replaced:
        insert_line = f"Icon={new_icon}\n"
        if entry_end_idx is not None:
            out.insert(entry_end_idx, insert_line)
        else:
            if out and not out[-1].endswith("\n"):
                out[-1] = out[-1] + "\n"
            out.append(insert_line)
    return "".join(out)


def list_installed_icon_names(extra_dirs: Optional[List[Path]] = None, limit: int = 350) -> List[str]:
    """Collect installed named app icons cleanly for browsing."""
    roots = list(extra_dirs) if extra_dirs is not None else [
        Path.home() / ".local" / "share" / "icons" / "hicolor",
        Path("/usr/share/icons/hicolor"),
        Path("/usr/share/icons/Adwaita"),
    ]
    names: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for pat in ("scalable/apps/*.svg", "48x48/apps/*.png", "scalable/status/*-symbolic.svg"):
            for p in root.glob(pat):
                stem = p.stem
                if stem:
                    names.add(stem)
                if len(names) >= limit:
                    return sorted(names)
    return sorted(names)


class IconOverrideManager:
    """Safely applies & resets per-app custom icons via ~/.local/share/applications/."""

    def __init__(
        self,
        *,
        user_apps_dir: Optional[Path] = None,
        system_apps_dirs: Optional[List[Path]] = None,
        data_dir: Optional[Path] = None,
        refresh_caches: bool = True,
    ) -> None:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        self.user_apps_dir = user_apps_dir or (data_home / "applications")
        self.system_apps_dirs = (
            system_apps_dirs
            if system_apps_dirs is not None
            else [
                Path("/usr/share/applications"),
                Path("/usr/local/share/applications"),
                Path("/var/lib/flatpak/exports/share/applications"),
            ]
        )
        self.data_dir = data_dir or default_pinestyle_data_dir()
        self.custom_icons_dir = self.data_dir / "custom-icons"
        self.overrides_file = self.data_dir / "overrides.json"
        self.refresh_caches = refresh_caches

    def _load_meta(self) -> Dict[str, Dict[str, object]]:
        if not self.overrides_file.exists():
            return {}
        try:
            data = json.loads(self.overrides_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_meta(self, meta: Dict[str, Dict[str, object]]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.overrides_file.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    def custom_desktop_ids(self) -> List[str]:
        return list(self._load_meta().keys())

    def has_override(self, desktop_id: str) -> bool:
        return desktop_id in self._load_meta()

    def _find_source_desktop(self, desktop_id: str) -> Optional[Path]:
        u = self.user_apps_dir / desktop_id
        if u.exists():
            return u
        for sdir in self.system_apps_dirs:
            cand = sdir / desktop_id
            if cand.exists():
                return cand
        return None

    def _ensure_user_desktop(self, desktop_id: str) -> tuple[Path, bool, str]:
        """Ensure user .desktop exists and return (user_path, created_new, original_icon)."""
        user_p = self.user_apps_dir / desktop_id
        self.user_apps_dir.mkdir(parents=True, exist_ok=True)
        created_new = not user_p.exists()
        src = user_p if not created_new else self._find_source_desktop(desktop_id)
        if src is None:
            raise FileNotFoundError(f"Desktop entry not found: {desktop_id}")

        raw_text = src.read_text(encoding="utf-8", errors="replace")
        orig_icon = ""
        in_entry = False
        for line in raw_text.splitlines():
            s = line.strip()
            if s.startswith("[") and s.endswith("]"):
                in_entry = s == "[Desktop Entry]"
                continue
            if in_entry and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                if k.strip() == "Icon":
                    orig_icon = v.strip()
                    break

        if created_new:
            shutil.copy2(src, user_p)
        return user_p, created_new, orig_icon

    def _post_update(self) -> None:
        if not self.refresh_caches:
            return
        try:
            subprocess.run(
                ["update-desktop-database", str(self.user_apps_dir)],
                capture_output=True,
                timeout=3.0,
                check=False,
            )
            icons_root = self.user_apps_dir.parent / "icons" / "hicolor"
            if icons_root.is_dir():
                subprocess.run(
                    ["gtk-update-icon-cache", "-f", "-t", str(icons_root)],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
        except Exception:
            pass

    def _write_icon_override(self, desktop_id: str, new_icon_val: str, custom_icon_file: str = "") -> str:
        user_p, created_new, detected_orig = self._ensure_user_desktop(desktop_id)
        meta = self._load_meta()
        if desktop_id not in meta:
            meta[desktop_id] = {
                "original_icon": detected_orig,
                "created_user_desktop": created_new,
                "custom_icon_file": custom_icon_file,
            }
        else:
            prev_file = str(meta[desktop_id].get("custom_icon_file", ""))
            if prev_file and prev_file != custom_icon_file:
                try:
                    Path(prev_file).unlink(missing_ok=True)
                except OSError:
                    pass
            meta[desktop_id]["custom_icon_file"] = custom_icon_file

        old_txt = user_p.read_text(encoding="utf-8", errors="replace")
        new_txt = _set_desktop_icon_line(old_txt, new_icon_val)
        user_p.write_text(new_txt, encoding="utf-8")
        try:
            os.utime(user_p, None)
        except OSError:
            pass
        self._save_meta(meta)
        self._post_update()
        return new_icon_val

    def apply_image_icon(self, desktop_id: str, image_path: Path) -> str:
        """Copy image file into custom-icons/ and point the app's Icon= to it."""
        if not image_path.exists():
            raise FileNotFoundError(f"Image not found: {image_path}")
        self.custom_icons_dir.mkdir(parents=True, exist_ok=True)
        ext = image_path.suffix.lower() or ".png"
        stem = desktop_id.removesuffix(".desktop")
        dest = self.custom_icons_dir / f"{stem}{ext}"
        if image_path.resolve() != dest.resolve():
            shutil.copy2(image_path, dest)
        return self._write_icon_override(desktop_id, str(dest), custom_icon_file=str(dest))

    def apply_named_icon(self, desktop_id: str, icon_name: str) -> str:
        clean = (icon_name or "").strip()
        if not clean:
            raise ValueError("Empty icon name")
        return self._write_icon_override(desktop_id, clean, custom_icon_file="")

    def apply_generated_svg_icon(
        self, desktop_id: str, *, glyph_id: str, palette_id: str, shape: str = "rounded"
    ) -> str:
        self.custom_icons_dir.mkdir(parents=True, exist_ok=True)
        stem = desktop_id.removesuffix(".desktop")
        dest = self.custom_icons_dir / f"{stem}.svg"
        svg = generate_custom_svg(glyph_id, palette_id, shape=shape)
        dest.write_text(svg, encoding="utf-8")
        return self._write_icon_override(desktop_id, str(dest), custom_icon_file=str(dest))

    def reset_icon(self, desktop_id: str) -> bool:
        """Restore original app icon and remove PineStyle's custom override."""
        meta = self._load_meta()
        rec = meta.pop(desktop_id, None)
        if rec is None:
            return False

        custom_file = str(rec.get("custom_icon_file", ""))
        if custom_file:
            try:
                Path(custom_file).unlink(missing_ok=True)
            except OSError:
                pass

        user_p = self.user_apps_dir / desktop_id
        if rec.get("created_user_desktop"):
            try:
                user_p.unlink(missing_ok=True)
            except OSError:
                pass
        elif user_p.exists():
            orig = str(rec.get("original_icon", ""))
            txt = user_p.read_text(encoding="utf-8", errors="replace")
            if orig:
                user_p.write_text(_set_desktop_icon_line(txt, orig), encoding="utf-8")
            try:
                os.utime(user_p, None)
            except OSError:
                pass

        self._save_meta(meta)
        self._post_update()
        return True

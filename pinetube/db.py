"""SQLite persistence and thumbnail disk cache for PineTube."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pinetube"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pinetube" / "thumbs"
DEFAULT_DB_PATH = DATA_DIR / "pinetube.db"

_THUMB_MAX_FILES = 200
_THUMB_MEM_CACHE: Dict[str, str] = {}
_THUMB_LOCK = threading.Lock()


class PineTubeDB:
    """Thread-safe SQLite storage for subscriptions, watch history, bookmarks, and preferences."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS subscriptions (
                    channel_id TEXT PRIMARY KEY,
                    channel_name TEXT NOT NULL,
                    channel_url TEXT NOT NULL DEFAULT '',
                    added_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS history (
                    video_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '',
                    duration INTEGER NOT NULL DEFAULT 0,
                    thumb_url TEXT NOT NULL DEFAULT '',
                    position REAL NOT NULL DEFAULT 0.0,
                    published TEXT NOT NULL DEFAULT '',
                    watched_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bookmarks (
                    video_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '',
                    duration INTEGER NOT NULL DEFAULT 0,
                    thumb_url TEXT NOT NULL DEFAULT '',
                    published TEXT NOT NULL DEFAULT '',
                    saved_at REAL NOT NULL
                )
                """
            )
            for tbl in ("history", "bookmarks"):
                cols = {
                    row[1]
                    for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                }
                if "published" not in cols:
                    conn.execute(
                        f"ALTER TABLE {tbl} ADD COLUMN published TEXT NOT NULL DEFAULT ''"
                    )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS prefs (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    # ------------------------------------------------------------------
    # Preferences
    # ------------------------------------------------------------------
    def get_pref(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM prefs WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_pref(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO prefs(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------
    def is_subscribed(self, channel_id: str) -> bool:
        if not channel_id:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM subscriptions WHERE channel_id = ?", (channel_id,)
            ).fetchone()
            return row is not None

    def add_subscription(self, channel_id: str, channel_name: str, channel_url: str = "") -> None:
        if not channel_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions(channel_id, channel_name, channel_url, added_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    channel_name = excluded.channel_name,
                    channel_url = CASE WHEN excluded.channel_url != '' THEN excluded.channel_url ELSE subscriptions.channel_url END
                """,
                (channel_id, channel_name or channel_id, channel_url or "", time.time()),
            )

    def remove_subscription(self, channel_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM subscriptions WHERE channel_id = ?", (channel_id,))

    def list_subscriptions(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT channel_id, channel_name, channel_url, added_at "
                "FROM subscriptions ORDER BY channel_name COLLATE NOCASE ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Watch History
    # ------------------------------------------------------------------
    def upsert_history(
        self,
        video_id: str,
        title: str,
        channel: str = "",
        channel_id: str = "",
        duration: int = 0,
        thumb_url: str = "",
        position: float = 0.0,
        published: str = "",
    ) -> None:
        if not video_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO history(video_id, title, channel, channel_id, duration, thumb_url, position, published, watched_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE history.title END,
                    channel = CASE WHEN excluded.channel != '' THEN excluded.channel ELSE history.channel END,
                    channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE history.channel_id END,
                    duration = CASE WHEN excluded.duration > 0 THEN excluded.duration ELSE history.duration END,
                    thumb_url = CASE WHEN excluded.thumb_url != '' THEN excluded.thumb_url ELSE history.thumb_url END,
                    position = excluded.position,
                    published = CASE WHEN excluded.published != '' THEN excluded.published ELSE history.published END,
                    watched_at = excluded.watched_at
                """,
                (
                    video_id,
                    title or video_id,
                    channel or "",
                    channel_id or "",
                    max(0, int(duration or 0)),
                    thumb_url or "",
                    max(0.0, float(position or 0.0)),
                    published or "",
                    time.time(),
                ),
            )

    def get_resume_position(self, video_id: str) -> float:
        if not video_id:
            return 0.0
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT position, duration FROM history WHERE video_id = ?", (video_id,)
            ).fetchone()
            if not row:
                return 0.0
            pos = float(row["position"] or 0.0)
            dur = float(row["duration"] or 0.0)
            if dur > 0 and pos >= dur - 8.0:
                return 0.0
            return pos if pos >= 3.0 else 0.0

    def list_history(self, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT video_id, title, channel, channel_id, duration, thumb_url, position, published, watched_at "
                "FROM history ORDER BY watched_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def clear_history(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM history")

    # ------------------------------------------------------------------
    # Bookmarks (Watch Later)
    # ------------------------------------------------------------------
    def is_bookmarked(self, video_id: str) -> bool:
        if not video_id:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM bookmarks WHERE video_id = ?", (video_id,)
            ).fetchone()
            return row is not None

    def add_bookmark(
        self,
        video_id: str,
        title: str,
        channel: str = "",
        channel_id: str = "",
        duration: int = 0,
        thumb_url: str = "",
        published: str = "",
    ) -> None:
        if not video_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bookmarks(video_id, title, channel, channel_id, duration, thumb_url, published, saved_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    title = excluded.title,
                    channel = excluded.channel,
                    published = CASE WHEN excluded.published != '' THEN excluded.published ELSE bookmarks.published END,
                    saved_at = excluded.saved_at
                """,
                (
                    video_id,
                    title or video_id,
                    channel or "",
                    channel_id or "",
                    max(0, int(duration or 0)),
                    thumb_url or "",
                    published or "",
                    time.time(),
                ),
            )

    def remove_bookmark(self, video_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM bookmarks WHERE video_id = ?", (video_id,))

    def list_bookmarks(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT video_id, title, channel, channel_id, duration, thumb_url, published, saved_at "
                "FROM bookmarks ORDER BY saved_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]


def _prune_thumb_cache() -> None:
    try:
        files = sorted(CACHE_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[_THUMB_MAX_FILES:]:
            stale.unlink(missing_ok=True)
    except Exception:
        pass


def fetch_thumbnail_async(url: str, callback: Callable[[Optional[str]], None]) -> None:
    """Download/cache a thumbnail on a worker thread and deliver the local file path."""
    if not url:
        callback(None)
        return

    with _THUMB_LOCK:
        cached = _THUMB_MEM_CACHE.get(url)
    if cached and os.path.exists(cached):
        callback(cached)
        return

    def worker() -> None:
        path: Optional[str] = None
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
            ext = ".webp" if ".webp" in url.lower() else ".jpg"
            dest = CACHE_DIR / f"{digest}{ext}"
            if not dest.exists() or dest.stat().st_size == 0:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "Mozilla/5.0 (Linux arm64) PineTube/1.0"},
                )
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    data = resp.read(2 * 1024 * 1024)
                if data:
                    tmp = dest.with_suffix(".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(dest)
                    _prune_thumb_cache()
            if dest.exists() and dest.stat().st_size > 0:
                path = str(dest)
                with _THUMB_LOCK:
                    _THUMB_MEM_CACHE[url] = path
        except Exception:
            path = None
        callback(path)

    threading.Thread(target=worker, daemon=True).start()

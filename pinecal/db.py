"""SQLite offline cache for PineCal calendars and events."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import get_data_dir

LOCAL_CALENDAR_HREF = "local://on-device"


class CalendarDatabase:
    """Thread-safe SQLite store for calendars and cached VEVENT records."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        if db_path is None:
            data_dir = get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "pinecal.db"
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS calendars (
                    href TEXT PRIMARY KEY,
                    displayname TEXT NOT NULL,
                    color TEXT DEFAULT '#3584e4',
                    ctag TEXT DEFAULT '',
                    enabled INTEGER DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS events (
                    calendar_href TEXT NOT NULL,
                    uid TEXT NOT NULL,
                    href TEXT DEFAULT '',
                    etag TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    dtstart_iso TEXT NOT NULL,
                    dtend_iso TEXT NOT NULL,
                    all_day INTEGER DEFAULT 0,
                    rrule TEXT DEFAULT '',
                    exdates TEXT DEFAULT '',
                    raw_ics TEXT DEFAULT '',
                    PRIMARY KEY (calendar_href, uid)
                );
                CREATE INDEX IF NOT EXISTS idx_events_cal ON events (calendar_href, dtstart_iso);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ensure_local_calendar(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO calendars (href, displayname, color, ctag, enabled)
                VALUES (?, 'Local Calendar', '#33d17a', '', 1)
                """,
                (LOCAL_CALENDAR_HREF,),
            )
            self._conn.commit()

    def upsert_calendars(self, cals: List[Dict[str, Any]]) -> None:
        with self._lock:
            for c in cals:
                self._conn.execute(
                    """
                    INSERT INTO calendars (href, displayname, color, ctag, enabled)
                    VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(href) DO UPDATE SET
                        displayname=excluded.displayname,
                        color=CASE WHEN excluded.color != '' THEN excluded.color ELSE calendars.color END,
                        ctag=excluded.ctag
                    """,
                    (
                        c["href"],
                        c.get("displayname") or "Calendar",
                        c.get("color") or "#3584e4",
                        c.get("ctag") or "",
                    ),
                )
            self._conn.commit()

    def prune_remote_calendars(self, valid_hrefs: Iterable[str]) -> None:
        keep = set(valid_hrefs) | {LOCAL_CALENDAR_HREF}
        with self._lock:
            rows = self._conn.execute("SELECT href FROM calendars").fetchall()
            for r in rows:
                if r["href"] not in keep:
                    self._conn.execute("DELETE FROM events WHERE calendar_href=?", (r["href"],))
                    self._conn.execute("DELETE FROM calendars WHERE href=?", (r["href"],))
            self._conn.commit()

    def set_calendar_enabled(self, href: str, enabled: bool) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE calendars SET enabled=? WHERE href=?",
                (1 if enabled else 0, href),
            )
            self._conn.commit()

    def get_calendars(self, only_enabled: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            if only_enabled:
                rows = self._conn.execute(
                    "SELECT * FROM calendars WHERE enabled=1 ORDER BY displayname COLLATE NOCASE"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM calendars ORDER BY displayname COLLATE NOCASE"
                ).fetchall()
            return [dict(r) for r in rows]

    def upsert_events(self, calendar_href: str, events: List[Dict[str, Any]]) -> None:
        with self._lock:
            for ev in events:
                self._conn.execute(
                    """
                    INSERT INTO events (
                        calendar_href, uid, href, etag, summary, location,
                        description, dtstart_iso, dtend_iso, all_day, rrule, exdates, raw_ics
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(calendar_href, uid) DO UPDATE SET
                        href=excluded.href,
                        etag=excluded.etag,
                        summary=excluded.summary,
                        location=excluded.location,
                        description=excluded.description,
                        dtstart_iso=excluded.dtstart_iso,
                        dtend_iso=excluded.dtend_iso,
                        all_day=excluded.all_day,
                        rrule=excluded.rrule,
                        exdates=excluded.exdates,
                        raw_ics=excluded.raw_ics
                    """,
                    (
                        calendar_href,
                        ev["uid"],
                        ev.get("href", ""),
                        ev.get("etag", ""),
                        ev.get("summary", "(No title)"),
                        ev.get("location", ""),
                        ev.get("description", ""),
                        ev["dtstart_iso"],
                        ev["dtend_iso"],
                        1 if ev.get("all_day") else 0,
                        ev.get("rrule", ""),
                        ev.get("exdates", ""),
                        ev.get("raw_ics", ""),
                    ),
                )
            self._conn.commit()

    def replace_calendar_events(self, calendar_href: str, events: List[Dict[str, Any]]) -> None:
        """Atomically replace cached events for a synced CalDAV calendar."""
        with self._lock:
            self._conn.execute("DELETE FROM events WHERE calendar_href=?", (calendar_href,))
            self._conn.commit()
        if events:
            self.upsert_events(calendar_href, events)

    def get_all_enabled_events(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.*, c.displayname AS calendar_name, c.color AS calendar_color
                FROM events e
                JOIN calendars c ON e.calendar_href = c.href
                WHERE c.enabled = 1
                ORDER BY e.dtstart_iso ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_event(self, calendar_href: str, uid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE calendar_href=? AND uid=?",
                (calendar_href, uid),
            ).fetchone()
            return dict(row) if row else None

    def delete_event(self, calendar_href: str, uid: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM events WHERE calendar_href=? AND uid=?",
                (calendar_href, uid),
            )
            self._conn.commit()

"""SQLite offline cache for PineMail folders and messages."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import get_data_dir


class MailDatabase:
    """Thread-safe SQLite store for cached folders and messages."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        if db_path is None:
            data_dir = get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "pinemail.db"
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS folders (
                    account_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    uidvalidity INTEGER DEFAULT 0,
                    unread_count INTEGER DEFAULT 0,
                    total_count INTEGER DEFAULT 0,
                    PRIMARY KEY (account_id, name)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    account_id TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uid INTEGER NOT NULL,
                    message_id TEXT DEFAULT '',
                    subject TEXT DEFAULT '',
                    sender TEXT DEFAULT '',
                    sender_email TEXT DEFAULT '',
                    recipients TEXT DEFAULT '',
                    cc TEXT DEFAULT '',
                    date_str TEXT DEFAULT '',
                    timestamp REAL DEFAULT 0,
                    flags TEXT DEFAULT '[]',
                    snippet TEXT DEFAULT '',
                    body_text TEXT DEFAULT '',
                    has_attachments INTEGER DEFAULT 0,
                    attachments_json TEXT DEFAULT '[]',
                    body_fetched INTEGER DEFAULT 0,
                    PRIMARY KEY (account_id, folder, uid)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_lookup
                    ON messages (account_id, folder, timestamp DESC, uid DESC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_folder_uidvalidity(self, account_id: str, folder: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT uidvalidity FROM folders WHERE account_id=? AND name=?",
                (account_id, folder),
            ).fetchone()
            return int(row["uidvalidity"]) if row else 0

    def set_folder_meta(
        self,
        account_id: str,
        name: str,
        display_name: str,
        uidvalidity: int = 0,
        unread_count: Optional[int] = None,
        total_count: Optional[int] = None,
    ) -> None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT unread_count, total_count, uidvalidity FROM folders WHERE account_id=? AND name=?",
                (account_id, name),
            ).fetchone()
            u_cnt = unread_count if unread_count is not None else (existing["unread_count"] if existing else 0)
            t_cnt = total_count if total_count is not None else (existing["total_count"] if existing else 0)
            u_val = uidvalidity if uidvalidity else (existing["uidvalidity"] if existing else 0)
            self._conn.execute(
                """
                INSERT INTO folders (account_id, name, display_name, uidvalidity, unread_count, total_count)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, name) DO UPDATE SET
                    display_name=excluded.display_name,
                    uidvalidity=CASE WHEN excluded.uidvalidity > 0 THEN excluded.uidvalidity ELSE folders.uidvalidity END,
                    unread_count=excluded.unread_count,
                    total_count=excluded.total_count
                """,
                (account_id, name, display_name, u_val, u_cnt, t_cnt),
            )
            self._conn.commit()

    def clear_folder_messages(self, account_id: str, folder: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE account_id=? AND folder=?",
                (account_id, folder),
            )
            self._conn.commit()

    def get_folders(self, account_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM folders WHERE account_id=?",
                (account_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_cached_uids(self, account_id: str, folder: str) -> set[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT uid FROM messages WHERE account_id=? AND folder=?",
                (account_id, folder),
            ).fetchall()
            return {int(r["uid"]) for r in rows}

    def prune_missing_uids(self, account_id: str, folder: str, server_uids: Iterable[int]) -> None:
        server_set = set(server_uids)
        cached = self.get_cached_uids(account_id, folder)
        stale = list(cached - server_set)
        if not stale:
            return
        with self._lock:
            for uid in stale:
                self._conn.execute(
                    "DELETE FROM messages WHERE account_id=? AND folder=? AND uid=?",
                    (account_id, folder, uid),
                )
            self._conn.commit()

    def upsert_messages(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        with self._lock:
            for m in rows:
                flags_json = json.dumps(list(m.get("flags", [])))
                atts_json = json.dumps(list(m.get("attachments", [])))
                self._conn.execute(
                    """
                    INSERT INTO messages (
                        account_id, folder, uid, message_id, subject, sender,
                        sender_email, recipients, cc, date_str, timestamp, flags,
                        snippet, body_text, has_attachments, attachments_json, body_fetched
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, folder, uid) DO UPDATE SET
                        message_id=CASE WHEN excluded.message_id != '' THEN excluded.message_id ELSE messages.message_id END,
                        subject=CASE WHEN excluded.subject != '' THEN excluded.subject ELSE messages.subject END,
                        sender=CASE WHEN excluded.sender != '' THEN excluded.sender ELSE messages.sender END,
                        sender_email=CASE WHEN excluded.sender_email != '' THEN excluded.sender_email ELSE messages.sender_email END,
                        recipients=CASE WHEN excluded.recipients != '' THEN excluded.recipients ELSE messages.recipients END,
                        cc=CASE WHEN excluded.cc != '' THEN excluded.cc ELSE messages.cc END,
                        date_str=CASE WHEN excluded.date_str != '' THEN excluded.date_str ELSE messages.date_str END,
                        timestamp=CASE WHEN excluded.timestamp > 0 THEN excluded.timestamp ELSE messages.timestamp END,
                        flags=excluded.flags,
                        snippet=CASE WHEN excluded.snippet != '' THEN excluded.snippet ELSE messages.snippet END,
                        body_text=CASE WHEN excluded.body_fetched = 1 THEN excluded.body_text ELSE messages.body_text END,
                        has_attachments=CASE WHEN excluded.body_fetched = 1 THEN excluded.has_attachments ELSE messages.has_attachments END,
                        attachments_json=CASE WHEN excluded.body_fetched = 1 THEN excluded.attachments_json ELSE messages.attachments_json END,
                        body_fetched=MAX(messages.body_fetched, excluded.body_fetched)
                    """,
                    (
                        m["account_id"],
                        m["folder"],
                        int(m["uid"]),
                        m.get("message_id", ""),
                        m.get("subject", "(No subject)"),
                        m.get("sender", ""),
                        m.get("sender_email", ""),
                        m.get("recipients", ""),
                        m.get("cc", ""),
                        m.get("date_str", ""),
                        float(m.get("timestamp", 0.0)),
                        flags_json,
                        m.get("snippet", ""),
                        m.get("body_text", ""),
                        1 if m.get("has_attachments") else 0,
                        atts_json,
                        1 if m.get("body_fetched") else 0,
                    ),
                )
            self._conn.commit()

    def update_message_flags(self, account_id: str, folder: str, uid: int, flags: List[str]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET flags=? WHERE account_id=? AND folder=? AND uid=?",
                (json.dumps(flags), account_id, folder, uid),
            )
            self._conn.commit()

    def update_message_body(
        self,
        account_id: str,
        folder: str,
        uid: int,
        body_text: str,
        snippet: str,
        attachments: List[Dict[str, Any]],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE messages
                SET body_text=?, snippet=?, has_attachments=?, attachments_json=?, body_fetched=1
                WHERE account_id=? AND folder=? AND uid=?
                """,
                (
                    body_text,
                    snippet,
                    1 if attachments else 0,
                    json.dumps(attachments),
                    account_id,
                    folder,
                    uid,
                ),
            )
            self._conn.commit()

    def delete_message(self, account_id: str, folder: str, uid: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE account_id=? AND folder=? AND uid=?",
                (account_id, folder, uid),
            )
            self._conn.commit()

    def get_messages(
        self,
        account_id: str,
        folder: str,
        query: str = "",
        limit: int = 120,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            q = (query or "").strip().lower()
            if q:
                like = f"%{q}%"
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE account_id=? AND folder=?
                      AND (lower(subject) LIKE ? OR lower(sender) LIKE ? OR lower(sender_email) LIKE ? OR lower(snippet) LIKE ? OR lower(body_text) LIKE ?)
                    ORDER BY timestamp DESC, uid DESC
                    LIMIT ?
                    """,
                    (account_id, folder, like, like, like, like, like, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE account_id=? AND folder=?
                    ORDER BY timestamp DESC, uid DESC
                    LIMIT ?
                    """,
                    (account_id, folder, limit),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_message(self, account_id: str, folder: str, uid: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE account_id=? AND folder=? AND uid=?",
                (account_id, folder, uid),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        try:
            item["flags"] = json.loads(item.get("flags") or "[]")
        except json.JSONDecodeError:
            item["flags"] = []
        try:
            item["attachments"] = json.loads(item.get("attachments_json") or "[]")
        except json.JSONDecodeError:
            item["attachments"] = []
        item["unread"] = "\\Seen" not in item["flags"]
        return item

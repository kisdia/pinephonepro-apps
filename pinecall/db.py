"""SQLite persistence for PineCall rules, call summaries, missions, and PineContacts lookup."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from .config import default_data_dir

PRIORITY_ORDER = {"low": 0, "normal": 1, "high": 2, "critical": 3}

MISSION_TEMPLATES: List[Tuple[str, str, str, str]] = [
    (
        "restaurant",
        "Book Restaurant",
        "Call to book a table for 2 on Friday at 19:30 under {user_name}. Ask if outdoor or quiet seating is available and confirm the booking reference.",
        "Confirmed date, time, party size, and booking name/reference.",
    ),
    (
        "hairdresser",
        "Book Hairdresser",
        "Call to book a haircut appointment for {user_name} on the earliest available weekday late afternoon (after 17:00) or Saturday morning.",
        "Confirmed appointment day, time, stylist name, and address if needed.",
    ),
    (
        "parcel",
        "Parcel Held Inquiry",
        "Find out why the parcel/delivery is being held or delayed, verify whether additional customs/address details or redelivery instructions are required, and arrange release or callback.",
        "Exact reason parcel is held, tracking/depot reference, and next action date.",
    ),
    (
        "hospital",
        "Hospital Appointment",
        "Speak with appointments/reception to book or reschedule {user_name}'s clinic appointment, wait politely on hold as needed, and record department, date, time, and clinician.",
        "Confirmed appointment date, time, clinic/department, and reference or callback plan.",
    ),
    (
        "support",
        "Find Right Support Contact",
        "Navigate customer support menus, explain the issue clearly, and find out the direct department, phone number, extension, or ticket reference to reach the right specialist.",
        "Direct department name, callback/direct phone number or extension, and ticket reference.",
    ),
    (
        "callback",
        "Request Callback",
        "Reach reception or the team, leave {user_name}'s name and callback availability ({callback_times}), and confirm when an agent will call back.",
        "Confirmed recipient, callback window, and any ticket/reference number.",
    ),
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_phone_digits(number: str) -> str:
    """Extract normalized trailing phone digits for reliable caller ID matching."""
    digits = re.sub(r"\D+", "", number or "")
    if len(digits) > 10 and digits.startswith("44"):
        digits = "0" + digits[2:]
    return digits[-10:] if len(digits) > 10 else digits


@dataclass
class IntentRule:
    id: Optional[int]
    name: str
    keywords: str
    priority: str = "normal"  # low | normal | high | critical
    action: str = "screen"    # notify_urgent | take_message | decline_end | transfer_ring | screen
    guidance: str = ""
    enabled: bool = True
    created_at: str = ""

    def keyword_list(self) -> List[str]:
        return [k.strip().lower() for k in self.keywords.split(",") if k.strip()]


@dataclass
class CallLog:
    id: Optional[int]
    direction: str            # incoming | outgoing | simulated
    number: str
    contact_name: str = ""
    mission_id: Optional[int] = None
    started_at: str = ""
    ended_at: str = ""
    duration_sec: int = 0
    status: str = "completed"  # completed | answered_human | missed | failed | simulated
    priority: str = "normal"   # low | normal | high | critical
    headline: str = ""
    summary: str = ""
    action_items: str = ""
    transcript: List[Dict[str, str]] = field(default_factory=list)
    notified: bool = False


@dataclass
class Mission:
    id: Optional[int]
    title: str
    target_name: str
    target_number: str
    mission_prompt: str
    success_criteria: str = ""
    template_kind: str = "custom"
    status: str = "queued"    # queued | active | retry_scheduled | completed | failed | paused | needs_user
    attempts: int = 0
    max_retries: int = 6
    retry_interval_min: int = 5
    max_hold_min: int = 45
    next_retry_at: str = ""
    last_attempt_at: str = ""
    result_summary: str = ""
    collected_info: str = ""
    created_at: str = ""
    updated_at: str = ""


class ContactsResolver:
    """Reads PineContacts address book entries (~/.local/share/pinecontacts/contacts.json)."""

    def __init__(self, contacts_file: Optional[Path] = None) -> None:
        if contacts_file is not None:
            self.contacts_file = contacts_file
        else:
            data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
            self.contacts_file = data_home / "pinecontacts" / "contacts.json"

    def list_callable_contacts(self) -> List[Tuple[str, str, str]]:
        """Return [(full_name, phone, company)] for contacts with a phone number."""
        if not self.contacts_file.exists():
            return []
        try:
            data = json.loads(self.contacts_file.read_text(encoding="utf-8"))
        except Exception:
            return []
        entries = data.get("contacts", []) if isinstance(data, dict) else []
        out: List[Tuple[str, str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("full_name", "")).strip() or "Unnamed"
            company = str(entry.get("company", "")).strip()
            for key in ("phone", "phone_alt", "whatsapp"):
                num = str(entry.get(key, "")).strip()
                if re.search(r"\d{4,}", num):
                    out.append((name, num, company))
                    break
        out.sort(key=lambda item: item[0].lower())
        return out

    def lookup(self, number: str) -> Optional[Dict[str, str]]:
        """Match an incoming or target number against PineContacts."""
        target_norm = normalize_phone_digits(number)
        if not target_norm or not self.contacts_file.exists():
            return None
        try:
            data = json.loads(self.contacts_file.read_text(encoding="utf-8"))
        except Exception:
            return None
        for entry in data.get("contacts", []):
            if not isinstance(entry, dict):
                continue
            for key in ("phone", "phone_alt", "whatsapp"):
                cand = normalize_phone_digits(str(entry.get(key, "")))
                if not cand:
                    continue
                if cand == target_norm or cand.endswith(target_norm[-8:]) or target_norm.endswith(cand[-8:]):
                    return {
                        "full_name": str(entry.get("full_name", "")).strip(),
                        "company": str(entry.get("company", "")).strip(),
                        "notes": str(entry.get("notes", "")).strip(),
                        "phone": str(entry.get(key, "")).strip(),
                    }
        return None


STARTER_RULES: List[Tuple[str, str, str, str, str]] = [
    (
        "DHL & Courier Deliveries",
        "dhl, parcel, courier, delivery, dpd, royal mail, fedex, ups, customs",
        "high",
        "notify_urgent",
        "Always treat courier/DHL calls as high priority: capture tracking number, depot/driver contact, delivery instructions or customs fee details, and tell them the user will act urgently.",
    ),
    (
        "Hospital, GP & Medical",
        "hospital, clinic, doctor, gp, nhs, appointment, surgery, pharmacy, ambulance",
        "critical",
        "notify_urgent",
        "Critical priority: record department, clinician name, appointment date/time or test instructions accurately and request immediate notification/takeover.",
    ),
    (
        "Estate Agents & Cold Sales",
        "estate agent, property, mortgage, valuation, double glazing, solar, insurance offer, cold call, sales",
        "low",
        "decline_end",
        "User does not want estate agent or unsolicited sales pitches. Politely state we are not interested, ask to remove the number from call lists, and end the call.",
    ),
    (
        "Customer Support Callbacks",
        "support, callback, reference, ticket, engineer, repair, broadband",
        "normal",
        "take_message",
        "Ask for caller name, company, ticket reference, and best direct callback number/hours.",
    ),
]


class PineCallDB:
    """Thread-safe SQLite repository for PineCall rules, logs, and missions."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or (default_data_dir() / "pinecall.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS intent_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    keywords TEXT NOT NULL,
                    priority TEXT NOT NULL DEFAULT 'normal',
                    action TEXT NOT NULL DEFAULT 'screen',
                    guidance TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS missions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    target_name TEXT NOT NULL DEFAULT '',
                    target_number TEXT NOT NULL,
                    mission_prompt TEXT NOT NULL,
                    success_criteria TEXT NOT NULL DEFAULT '',
                    template_kind TEXT NOT NULL DEFAULT 'custom',
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 6,
                    retry_interval_min INTEGER NOT NULL DEFAULT 5,
                    max_hold_min INTEGER NOT NULL DEFAULT 45,
                    next_retry_at TEXT NOT NULL DEFAULT '',
                    last_attempt_at TEXT NOT NULL DEFAULT '',
                    result_summary TEXT NOT NULL DEFAULT '',
                    collected_info TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS call_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    direction TEXT NOT NULL,
                    number TEXT NOT NULL,
                    contact_name TEXT NOT NULL DEFAULT '',
                    mission_id INTEGER,
                    started_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL DEFAULT '',
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'completed',
                    priority TEXT NOT NULL DEFAULT 'normal',
                    headline TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    action_items TEXT NOT NULL DEFAULT '',
                    transcript_json TEXT NOT NULL DEFAULT '[]',
                    notified INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(mission_id) REFERENCES missions(id) ON DELETE SET NULL
                );
                """
            )
            count = conn.execute("SELECT COUNT(*) FROM intent_rules").fetchone()[0]
            if count == 0:
                now = utc_now_iso()
                for name, kw, prio, act, guide in STARTER_RULES:
                    conn.execute(
                        """
                        INSERT INTO intent_rules (name, keywords, priority, action, guidance, enabled, created_at)
                        VALUES (?, ?, ?, ?, ?, 1, ?)
                        """,
                        (name, kw, prio, act, guide, now),
                    )

    # ------------------------------------------------------------------
    # Intent Rules
    # ------------------------------------------------------------------
    def list_rules(self, enabled_only: bool = False) -> List[IntentRule]:
        sql = "SELECT * FROM intent_rules"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [
            IntentRule(
                id=r["id"],
                name=r["name"],
                keywords=r["keywords"],
                priority=r["priority"],
                action=r["action"],
                guidance=r["guidance"],
                enabled=bool(r["enabled"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def upsert_rule(self, rule: IntentRule) -> int:
        now = rule.created_at or utc_now_iso()
        with self._connect() as conn:
            if rule.id is None:
                cur = conn.execute(
                    """
                    INSERT INTO intent_rules (name, keywords, priority, action, guidance, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (rule.name, rule.keywords, rule.priority, rule.action, rule.guidance, int(rule.enabled), now),
                )
                return int(cur.lastrowid)
            conn.execute(
                """
                UPDATE intent_rules
                SET name=?, keywords=?, priority=?, action=?, guidance=?, enabled=?
                WHERE id=?
                """,
                (rule.name, rule.keywords, rule.priority, rule.action, rule.guidance, int(rule.enabled), rule.id),
            )
            return rule.id

    def set_rule_enabled(self, rule_id: int, enabled: bool) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE intent_rules SET enabled=? WHERE id=?", (int(enabled), rule_id))

    def delete_rule(self, rule_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM intent_rules WHERE id=?", (rule_id,))

    def match_intent_rules(self, text: str) -> List[IntentRule]:
        """Return enabled rules matching any keyword inside `text`."""
        hay = (text or "").lower()
        if not hay:
            return []
        matched: List[IntentRule] = []
        for rule in self.list_rules(enabled_only=True):
            if any(kw in hay for kw in rule.keyword_list()):
                matched.append(rule)
        return matched

    # ------------------------------------------------------------------
    # Call Logs
    # ------------------------------------------------------------------
    def save_call_log(self, log: CallLog) -> int:
        started = log.started_at or utc_now_iso()
        tjson = json.dumps(log.transcript, ensure_ascii=False)
        with self._connect() as conn:
            if log.id is None:
                cur = conn.execute(
                    """
                    INSERT INTO call_logs (
                        direction, number, contact_name, mission_id, started_at, ended_at,
                        duration_sec, status, priority, headline, summary, action_items,
                        transcript_json, notified
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        log.direction,
                        log.number,
                        log.contact_name,
                        log.mission_id,
                        started,
                        log.ended_at,
                        int(log.duration_sec),
                        log.status,
                        log.priority,
                        log.headline,
                        log.summary,
                        log.action_items,
                        tjson,
                        int(log.notified),
                    ),
                )
                return int(cur.lastrowid)
            conn.execute(
                """
                UPDATE call_logs SET
                    direction=?, number=?, contact_name=?, mission_id=?, started_at=?, ended_at=?,
                    duration_sec=?, status=?, priority=?, headline=?, summary=?, action_items=?,
                    transcript_json=?, notified=?
                WHERE id=?
                """,
                (
                    log.direction,
                    log.number,
                    log.contact_name,
                    log.mission_id,
                    started,
                    log.ended_at,
                    int(log.duration_sec),
                    log.status,
                    log.priority,
                    log.headline,
                    log.summary,
                    log.action_items,
                    tjson,
                    int(log.notified),
                    log.id,
                ),
            )
            return log.id

    def list_call_logs(self, limit: int = 80) -> List[CallLog]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM call_logs ORDER BY started_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: List[CallLog] = []
        for r in rows:
            try:
                transcript = json.loads(r["transcript_json"] or "[]")
            except Exception:
                transcript = []
            out.append(
                CallLog(
                    id=r["id"],
                    direction=r["direction"],
                    number=r["number"],
                    contact_name=r["contact_name"],
                    mission_id=r["mission_id"],
                    started_at=r["started_at"],
                    ended_at=r["ended_at"],
                    duration_sec=r["duration_sec"],
                    status=r["status"],
                    priority=r["priority"],
                    headline=r["headline"],
                    summary=r["summary"],
                    action_items=r["action_items"],
                    transcript=transcript,
                    notified=bool(r["notified"]),
                )
            )
        return out

    def delete_call_log(self, log_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM call_logs WHERE id=?", (log_id,))

    # ------------------------------------------------------------------
    # Outbound Missions
    # ------------------------------------------------------------------
    def _row_to_mission(self, r: sqlite3.Row) -> Mission:
        return Mission(
            id=r["id"],
            title=r["title"],
            target_name=r["target_name"],
            target_number=r["target_number"],
            mission_prompt=r["mission_prompt"],
            success_criteria=r["success_criteria"],
            template_kind=r["template_kind"],
            status=r["status"],
            attempts=r["attempts"],
            max_retries=r["max_retries"],
            retry_interval_min=r["retry_interval_min"],
            max_hold_min=r["max_hold_min"],
            next_retry_at=r["next_retry_at"],
            last_attempt_at=r["last_attempt_at"],
            result_summary=r["result_summary"],
            collected_info=r["collected_info"],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def upsert_mission(self, m: Mission) -> int:
        now = utc_now_iso()
        created = m.created_at or now
        with self._connect() as conn:
            if m.id is None:
                cur = conn.execute(
                    """
                    INSERT INTO missions (
                        title, target_name, target_number, mission_prompt, success_criteria,
                        template_kind, status, attempts, max_retries, retry_interval_min,
                        max_hold_min, next_retry_at, last_attempt_at, result_summary,
                        collected_info, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        m.title,
                        m.target_name,
                        m.target_number,
                        m.mission_prompt,
                        m.success_criteria,
                        m.template_kind,
                        m.status,
                        int(m.attempts),
                        int(m.max_retries),
                        int(m.retry_interval_min),
                        int(m.max_hold_min),
                        m.next_retry_at,
                        m.last_attempt_at,
                        m.result_summary,
                        m.collected_info,
                        created,
                        now,
                    ),
                )
                return int(cur.lastrowid)
            conn.execute(
                """
                UPDATE missions SET
                    title=?, target_name=?, target_number=?, mission_prompt=?, success_criteria=?,
                    template_kind=?, status=?, attempts=?, max_retries=?, retry_interval_min=?,
                    max_hold_min=?, next_retry_at=?, last_attempt_at=?, result_summary=?,
                    collected_info=?, updated_at=?
                WHERE id=?
                """,
                (
                    m.title,
                    m.target_name,
                    m.target_number,
                    m.mission_prompt,
                    m.success_criteria,
                    m.template_kind,
                    m.status,
                    int(m.attempts),
                    int(m.max_retries),
                    int(m.retry_interval_min),
                    int(m.max_hold_min),
                    m.next_retry_at,
                    m.last_attempt_at,
                    m.result_summary,
                    m.collected_info,
                    now,
                    m.id,
                ),
            )
            return m.id

    def get_mission(self, mission_id: int) -> Optional[Mission]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM missions WHERE id=?", (mission_id,)).fetchone()
        return self._row_to_mission(row) if row else None

    def list_missions(self) -> List[Mission]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM missions
                ORDER BY CASE status
                    WHEN 'active' THEN 0
                    WHEN 'needs_user' THEN 1
                    WHEN 'queued' THEN 2
                    WHEN 'retry_scheduled' THEN 3
                    WHEN 'paused' THEN 4
                    WHEN 'completed' THEN 5
                    ELSE 6
                END, updated_at DESC, id DESC
                """
            ).fetchall()
        return [self._row_to_mission(r) for r in rows]

    def get_due_missions(self, now_iso: Optional[str] = None) -> List[Mission]:
        """Return missions eligible for immediate or scheduled dialing."""
        now = now_iso or utc_now_iso()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM missions
                WHERE status = 'queued'
                   OR (status = 'retry_scheduled' AND (next_retry_at = '' OR next_retry_at <= ?))
                ORDER BY id ASC
                """,
                (now,),
            ).fetchall()
        return [self._row_to_mission(r) for r in rows]

    def has_pending_missions(self) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM missions WHERE status IN ('queued', 'retry_scheduled', 'active') LIMIT 1"
            ).fetchone()
        return row is not None

    def delete_mission(self, mission_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM missions WHERE id=?", (mission_id,))

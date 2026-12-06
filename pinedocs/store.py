"""SQLite + FTS5 persistent offline storage for PineDocs."""

from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from . import BUNDLE_VERSION, CATEGORIES
from .curated_docs import get_curated_docs
from .models import DocEntry, SearchHit

DEFAULT_DB_DIR = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "pinedocs"
DEFAULT_DB_PATH = DEFAULT_DB_DIR / "pinedocs.db"
DEFAULT_BUNDLE_PATH = Path(__file__).resolve().parent / "data" / "bundled_docs.json.gz"


def sanitize_fts_query(query: str) -> str:
    """Convert arbitrary user input into a safe FTS5 prefix-AND query string."""
    tokens = re.findall(r"[0-9A-Za-z_]+", query or "")
    if not tokens:
        return ""
    return " AND ".join(f'"{tok}"*' for tok in tokens[:10])


class DocStore:
    """Thread-safe per-call SQLite FTS5 store managing offline PinePhone Pro docs."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        bundle_path: Optional[Path] = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.bundle_path = Path(bundle_path) if bundle_path is not None else DEFAULT_BUNDLE_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.ensure_initialized()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS docs (
                    slug TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    breadcrumb TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    content_md TEXT NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_docs_cat_order ON docs(category, sort_order, title);

                CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
                    slug UNINDEXED,
                    title,
                    breadcrumb,
                    category,
                    content_md,
                    tokenize='unicode61 remove_diacritics 2'
                );

                CREATE TABLE IF NOT EXISTS bookmarks (
                    slug TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def _load_bundle_entries(self) -> Tuple[List[DocEntry], str]:
        if self.bundle_path.is_file():
            with gzip.open(self.bundle_path, "rt", encoding="utf-8") as fh:
                payload = json.load(fh)
            raw_docs = payload.get("docs", []) if isinstance(payload, dict) else []
            entries = [DocEntry.from_dict(item) for item in raw_docs if item.get("slug")]
            built_at = str(payload.get("generated_at", "")) if isinstance(payload, dict) else ""
            if entries:
                return entries, built_at
        return get_curated_docs(), datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def ensure_initialized(self) -> None:
        """Populate SQLite FTS5 index from local offline bundle on first run or version bump."""
        with self._connect() as conn:
            count_row = conn.execute("SELECT COUNT(*) AS n FROM docs").fetchone()
            meta_row = conn.execute("SELECT value FROM meta WHERE key='bundle_version'").fetchone()
            cur_ver = int(meta_row["value"]) if meta_row and meta_row["value"].isdigit() else 0
            if count_row and int(count_row["n"]) > 0 and cur_ver >= BUNDLE_VERSION:
                return

        entries, built_at = self._load_bundle_entries()
        self._upsert_many(conn_entries=entries, clear_all=True)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('bundle_version', ?)",
                (str(BUNDLE_VERSION),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('last_sync', ?)",
                (built_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),),
            )

    def _upsert_many(self, conn_entries: Sequence[DocEntry], clear_all: bool = False) -> None:
        with self._connect() as conn:
            if clear_all:
                conn.execute("DELETE FROM docs")
                conn.execute("DELETE FROM docs_fts")
            for doc in conn_entries:
                conn.execute("DELETE FROM docs_fts WHERE slug = ?", (doc.slug,))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO docs
                    (slug, category, source_name, source_url, breadcrumb, title, summary, content_md, sort_order, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc.slug,
                        doc.category,
                        doc.source_name,
                        doc.source_url,
                        doc.breadcrumb,
                        doc.title,
                        doc.summary,
                        doc.content_md,
                        doc.sort_order,
                        doc.updated_at,
                    ),
                )
                conn.execute(
                    "INSERT INTO docs_fts (slug, title, breadcrumb, category, content_md) VALUES (?, ?, ?, ?, ?)",
                    (doc.slug, doc.title, doc.breadcrumb, doc.category, doc.content_md),
                )

    def replace_sources(self, entries: Sequence[DocEntry], synced_at: str = "") -> int:
        """Replace online-synced entries while keeping curated guides and bookmarks intact."""
        if not entries:
            return 0
        stamp = synced_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        incoming_sources = {e.source_name for e in entries if e.source_name}
        with self._connect() as conn:
            if incoming_sources:
                placeholders = ",".join("?" for _ in incoming_sources)
                old_slugs = [
                    r["slug"]
                    for r in conn.execute(
                        f"SELECT slug FROM docs WHERE source_name IN ({placeholders})",
                        tuple(incoming_sources),
                    ).fetchall()
                ]
                for slug in old_slugs:
                    conn.execute("DELETE FROM docs_fts WHERE slug = ?", (slug,))
                conn.execute(
                    f"DELETE FROM docs WHERE source_name IN ({placeholders})",
                    tuple(incoming_sources),
                )
        self._upsert_many(entries, clear_all=False)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('last_sync', ?)",
                (stamp,),
            )
        return len(entries)

    def search(self, query: str = "", category: str = "all", limit: int = 160) -> List[SearchHit]:
        """Search all offline docs using FTS5 BM25 ranking with clean fallback."""
        q_clean = (query or "").strip()
        fts_expr = sanitize_fts_query(q_clean)

        with self._connect() as conn:
            if not fts_expr and not q_clean:
                if category == "saved":
                    rows = conn.execute(
                        """
                        SELECT d.slug, d.category, d.source_name, d.breadcrumb, d.title, d.summary AS snippet, 1 AS bookmarked
                        FROM docs d
                        INNER JOIN bookmarks b ON b.slug = d.slug
                        ORDER BY b.created_at DESC, d.sort_order ASC
                        LIMIT ?
                        """,
                        (limit,),
                    ).fetchall()
                elif category != "all":
                    rows = conn.execute(
                        """
                        SELECT d.slug, d.category, d.source_name, d.breadcrumb, d.title, d.summary AS snippet,
                               CASE WHEN b.slug IS NOT NULL THEN 1 ELSE 0 END AS bookmarked
                        FROM docs d
                        LEFT JOIN bookmarks b ON b.slug = d.slug
                        WHERE d.category = ?
                        ORDER BY d.sort_order ASC, d.title ASC
                        LIMIT ?
                        """,
                        (category, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT d.slug, d.category, d.source_name, d.breadcrumb, d.title, d.summary AS snippet,
                               CASE WHEN b.slug IS NOT NULL THEN 1 ELSE 0 END AS bookmarked
                        FROM docs d
                        LEFT JOIN bookmarks b ON b.slug = d.slug
                        ORDER BY d.sort_order ASC, d.title ASC
                        LIMIT ?
                        """,
                        (limit,),
                    ).fetchall()
                return [self._row_to_hit(r) for r in rows]

            rows = []
            if fts_expr:
                where_parts = ["docs_fts MATCH ?"]
                params: List[object] = [fts_expr]
                if category == "saved":
                    where_parts.append("b.slug IS NOT NULL")
                elif category != "all":
                    where_parts.append("d.category = ?")
                    params.append(category)
                params.append(limit)
                sql = f"""
                    SELECT d.slug, d.category, d.source_name, d.breadcrumb, d.title,
                           snippet(docs_fts, 4, '«', '»', '…', 18) AS snippet,
                           CASE WHEN b.slug IS NOT NULL THEN 1 ELSE 0 END AS bookmarked
                    FROM docs_fts
                    INNER JOIN docs d ON d.slug = docs_fts.slug
                    LEFT JOIN bookmarks b ON b.slug = d.slug
                    WHERE {' AND '.join(where_parts)}
                    ORDER BY bm25(docs_fts, 0.0, 10.0, 4.0, 2.0, 1.0), d.sort_order ASC
                    LIMIT ?
                """
                rows = conn.execute(sql, tuple(params)).fetchall()

            if not rows and q_clean:
                like = f"%{q_clean}%"
                where_parts = ["(d.title LIKE ? OR d.breadcrumb LIKE ? OR d.content_md LIKE ?)"]
                params = [like, like, like]
                if category == "saved":
                    where_parts.append("b.slug IS NOT NULL")
                elif category != "all":
                    where_parts.append("d.category = ?")
                    params.append(category)
                params.append(limit)
                sql = f"""
                    SELECT d.slug, d.category, d.source_name, d.breadcrumb, d.title, d.summary AS snippet,
                           CASE WHEN b.slug IS NOT NULL THEN 1 ELSE 0 END AS bookmarked
                    FROM docs d
                    LEFT JOIN bookmarks b ON b.slug = d.slug
                    WHERE {' AND '.join(where_parts)}
                    ORDER BY CASE WHEN d.title LIKE ? THEN 0 ELSE 1 END, d.sort_order ASC
                    LIMIT ?
                """
                params = [like, like, like] + params[3:-1] + [like, limit]
                rows = conn.execute(sql, tuple(params)).fetchall()

            return [self._row_to_hit(r) for r in rows]

    @staticmethod
    def _row_to_hit(row: sqlite3.Row) -> SearchHit:
        snippet = re.sub(r"\s+", " ", str(row["snippet"] or "")).strip()
        return SearchHit(
            slug=str(row["slug"]),
            category=str(row["category"]),
            source_name=str(row["source_name"]),
            breadcrumb=str(row["breadcrumb"]),
            title=str(row["title"]),
            snippet=snippet,
            bookmarked=bool(row["bookmarked"]),
        )

    def get_doc(self, slug: str) -> Optional[DocEntry]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM docs WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        return DocEntry(
            slug=str(row["slug"]),
            category=str(row["category"]),
            source_name=str(row["source_name"]),
            source_url=str(row["source_url"]),
            breadcrumb=str(row["breadcrumb"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            content_md=str(row["content_md"]),
            sort_order=int(row["sort_order"]),
            updated_at=str(row["updated_at"]),
        )

    def get_neighbors(self, slug: str, category: str = "all") -> Tuple[Optional[str], Optional[str]]:
        """Return (prev_slug, next_slug) within the active category filter."""
        with self._connect() as conn:
            if category == "saved":
                rows = conn.execute(
                    """
                    SELECT d.slug FROM docs d
                    INNER JOIN bookmarks b ON b.slug = d.slug
                    ORDER BY b.created_at DESC, d.sort_order ASC
                    """
                ).fetchall()
            elif category != "all":
                rows = conn.execute(
                    "SELECT slug FROM docs WHERE category = ? ORDER BY sort_order ASC, title ASC",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT slug FROM docs ORDER BY sort_order ASC, title ASC"
                ).fetchall()
        slugs = [str(r["slug"]) for r in rows]
        if slug not in slugs:
            return None, None
        idx = slugs.index(slug)
        prev_slug = slugs[idx - 1] if idx > 0 else None
        next_slug = slugs[idx + 1] if idx + 1 < len(slugs) else None
        return prev_slug, next_slug

    def is_bookmarked(self, slug: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM bookmarks WHERE slug = ?", (slug,)).fetchone()
        return row is not None

    def toggle_bookmark(self, slug: str) -> bool:
        now_str = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM bookmarks WHERE slug = ?", (slug,)).fetchone()
            if row:
                conn.execute("DELETE FROM bookmarks WHERE slug = ?", (slug,))
                return False
            conn.execute(
                "INSERT OR REPLACE INTO bookmarks(slug, created_at) VALUES(?, ?)",
                (slug, now_str),
            )
            return True

    def category_counts(self) -> Dict[str, int]:
        counts = {key: 0 for key, _ in CATEGORIES}
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM docs").fetchone()
            counts["all"] = int(total["n"]) if total else 0
            for row in conn.execute("SELECT category, COUNT(*) AS n FROM docs GROUP BY category"):
                counts[str(row["category"])] = int(row["n"])
            saved = conn.execute(
                "SELECT COUNT(*) AS n FROM bookmarks b INNER JOIN docs d ON d.slug = b.slug"
            ).fetchone()
            counts["saved"] = int(saved["n"]) if saved else 0
        return counts

    def get_stats(self) -> Dict[str, str]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM docs").fetchone()
            sync_row = conn.execute("SELECT value FROM meta WHERE key='last_sync'").fetchone()
        return {
            "total_docs": str(int(total["n"]) if total else 0),
            "last_sync": str(sync_row["value"]) if sync_row else "Bundled offline",
        }

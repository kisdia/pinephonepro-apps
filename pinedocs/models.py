"""Data models for PineDocs documentation entries and FTS5 search hits."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict


@dataclass
class DocEntry:
    """Represents a single searchable documentation section or guide."""

    slug: str
    category: str
    source_name: str
    source_url: str
    breadcrumb: str
    title: str
    summary: str
    content_md: str
    sort_order: int = 0
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DocEntry":
        return cls(
            slug=str(data.get("slug", "")),
            category=str(data.get("category", "pine64_full")),
            source_name=str(data.get("source_name", "")),
            source_url=str(data.get("source_url", "")),
            breadcrumb=str(data.get("breadcrumb", "")),
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            content_md=str(data.get("content_md", "")),
            sort_order=int(data.get("sort_order", 0)),
            updated_at=str(data.get("updated_at", "")),
        )


@dataclass
class SearchHit:
    """Lightweight search result or list row returned by DocStore."""

    slug: str
    category: str
    source_name: str
    breadcrumb: str
    title: str
    snippet: str
    bookmarked: bool = False

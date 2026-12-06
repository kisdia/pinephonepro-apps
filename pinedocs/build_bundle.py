"""Build the compressed offline PineDocs documentation bundle (`data/bundled_docs.json.gz`)."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from . import BUNDLE_VERSION
from .curated_docs import get_curated_docs
from .models import DocEntry
from .scraper import fetch_online_docs

BUNDLE_OUT = Path(__file__).resolve().parent / "data" / "bundled_docs.json.gz"


def build_bundle(out_path: Path = BUNDLE_OUT, *, offline_only: bool = False) -> Dict[str, int]:
    """Fetch ungated online PinePhone Pro docs, merge curated guides, and write gzip bundle."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entries: List[DocEntry] = []
    warnings: List[str] = []

    if not offline_only:
        online_entries, warnings = fetch_online_docs(timeout=20.0)
        entries.extend(online_entries)

    curated_entries = get_curated_docs(updated_at=now_str)
    entries.extend(curated_entries)

    deduped: List[DocEntry] = []
    seen = set()
    for e in entries:
        if e.slug and e.slug not in seen:
            seen.add(e.slug)
            deduped.append(e)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "bundle_version": BUNDLE_VERSION,
        "generated_at": now_str,
        "warnings": warnings,
        "docs": [e.to_dict() for e in deduped],
    }
    with gzip.open(out_path, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))

    counts: Dict[str, int] = {}
    for e in deduped:
        counts[e.category] = counts.get(e.category, 0) + 1
    if warnings:
        for w in warnings:
            print(f"[WARN] {w}")
    size_kb = out_path.stat().st_size / 1024.0
    print(f"Wrote {len(deduped)} docs -> {out_path} ({size_kb:.1f} KiB)")
    print("Categories:", counts)
    return counts


if __name__ == "__main__":
    build_bundle()

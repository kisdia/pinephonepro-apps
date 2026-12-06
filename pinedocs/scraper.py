"""HTML documentation scrapers and HTML-to-Markdown converters for ungated PinePhone Pro sources."""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Set, Tuple

from bs4 import BeautifulSoup, NavigableString, Tag

from .models import DocEntry

PINE64_FULL_URL = "https://pine64.org/documentation/PinePhone_Pro/_full/"
PINE64_WIKI_URL = "https://wiki.pine64.org/wiki/PinePhone_Pro"
TOWBOOT_URL = "https://tow-boot.org/devices/pine64-pinephonePro.html"
XNUX_MODEM_URL = "https://xnux.eu/devices/feature/modem-pp.html"

_PINE64_FOOTER_TITLES = {
    "get in touch",
    "news",
    "pine store",
    "hoster",
    "guidelines",
}


def _clean_ws(text: str) -> str:
    return re.sub(r"[ \t\r\n]+", " ", text).strip()


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "section"


def _make_summary(md: str, max_len: int = 160) -> str:
    for raw in md.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "```", "|", "---")):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"^>\s*(\[![A-Z]+\]\s*)?", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"[`*_]+", "", line).strip()
        if len(line) >= 12:
            if len(line) > max_len:
                return line[: max_len - 1].rstrip() + "…"
            return line
    return ""


def _inline_md(node: Tag | NavigableString, base_url: str) -> str:
    """Convert inline HTML nodes into compact Markdown text."""
    if isinstance(node, NavigableString):
        return re.sub(r"[ \t\r\n]+", " ", str(node))
    if not isinstance(node, Tag):
        return ""
    name = (node.name or "").lower()
    if name in ("script", "style", "noscript", "svg"):
        return ""
    if name == "br":
        return "\n"
    if name == "code":
        code_txt = node.get_text("", strip=False).strip()
        return f"`{code_txt}`" if code_txt else ""
    if name in ("strong", "b"):
        inner = "".join(_inline_md(ch, base_url) for ch in node.children).strip()
        return f"**{inner}**" if inner else ""
    if name in ("em", "i"):
        inner = "".join(_inline_md(ch, base_url) for ch in node.children).strip()
        return f"*{inner}*" if inner else ""
    if name == "a":
        inner = "".join(_inline_md(ch, base_url) for ch in node.children).strip()
        href = (node.get("href") or "").strip()
        if not inner:
            return ""
        if href and not href.startswith("#") and base_url:
            href = urllib.parse.urljoin(base_url, href)
        if href and not href.startswith("javascript:"):
            return f"[{inner}]({href})"
        return inner
    if name == "img":
        alt = (node.get("alt") or "").strip()
        return f"[{alt}]" if alt else ""
    return "".join(_inline_md(ch, base_url) for ch in node.children)


def _table_to_md(table: Tag, base_url: str) -> str:
    rows: List[List[str]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            cells = tr.find_all(["th", "td"])
        vals = [
            _clean_ws("".join(_inline_md(ch, base_url) for ch in c.children)).replace("|", "\\|")
            for c in cells
        ]
        if any(vals):
            rows.append(vals)
    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    norm = [r + [""] * (ncols - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join("---" for _ in range(ncols)) + " |",
    ]
    for r in norm[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _list_to_md(lst: Tag, base_url: str, indent: int = 0) -> str:
    ordered = (lst.name or "").lower() == "ol"
    out: List[str] = []
    idx = 1
    for li in lst.find_all("li", recursive=False):
        prefix = f"{idx}. " if ordered else "- "
        parts: List[str] = []
        nested: List[str] = []
        for ch in li.children:
            if isinstance(ch, Tag) and (ch.name or "").lower() in ("ul", "ol"):
                nested.append(_list_to_md(ch, base_url, indent + 2))
            elif isinstance(ch, Tag) and (ch.name or "").lower() == "pre":
                code = ch.get_text("\n", strip=False).strip("\n")
                if code:
                    nested.append("```\n" + code + "\n```")
            else:
                parts.append(_inline_md(ch, base_url))
        text = _clean_ws("".join(parts))
        if text:
            out.append((" " * indent) + prefix + text)
            idx += 1
        for nblk in nested:
            if nblk:
                out.append(nblk)
    return "\n".join(out)


def _node_to_md(node: Tag | NavigableString, base_url: str, out_blocks: List[str]) -> None:
    if isinstance(node, NavigableString):
        txt = _clean_ws(str(node))
        if txt:
            out_blocks.append(txt)
        return
    if not isinstance(node, Tag):
        return
    name = (node.name or "").lower()
    if name in ("script", "style", "noscript", "svg", "nav", "header", "footer"):
        return
    classes = set(node.get("class") or [])
    if classes & {"mw-editsection", "navbox", "vertical-navbox", "toc"}:
        return
    if node.get("id") in ("toc",):
        return

    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        txt = _clean_ws("".join(_inline_md(ch, base_url) for ch in node.children))
        if txt:
            lvl = min(4, max(2, int(name[1])))
            out_blocks.append(f"{'#' * lvl} {txt}")
        return

    if name == "pre":
        code = node.get_text("", strip=False).strip("\n")
        if code.strip():
            lang = ""
            code_tag = node.find("code")
            if isinstance(code_tag, Tag):
                for cls in code_tag.get("class") or []:
                    if cls.startswith("language-"):
                        lang = cls.split("-", 1)[1]
                        break
            out_blocks.append(f"```{lang}\n{code}\n```")
        return

    if name == "table":
        tbl = _table_to_md(node, base_url)
        if tbl:
            out_blocks.append(tbl)
        return

    if name in ("ul", "ol"):
        lst = _list_to_md(node, base_url)
        if lst:
            out_blocks.append(lst)
        return

    if name == "blockquote":
        inner = html_nodes_to_markdown(list(node.children), base_url)
        if inner:
            quoted = "\n".join(f"> {ln}" if ln else ">" for ln in inner.splitlines())
            out_blocks.append(quoted)
        return

    if name in ("p", "dt", "dd"):
        txt = _clean_ws("".join(_inline_md(ch, base_url) for ch in node.children))
        if name == "dt" and txt:
            out_blocks.append(f"**{txt}**")
        elif txt:
            out_blocks.append(txt)
        return

    if name == "dl":
        for ch in node.children:
            _node_to_md(ch, base_url, out_blocks)
        return

    # Generic container (div, section, figure, etc.)
    if "highlight" in classes or "chroma" in classes:
        pre = node.find("pre")
        if isinstance(pre, Tag):
            _node_to_md(pre, base_url, out_blocks)
            return

    inline_buf: List[str] = []
    block_tags = {"p", "div", "section", "article", "ul", "ol", "pre", "table", "blockquote", "dl", "h1", "h2", "h3", "h4", "h5", "h6", "hr"}

    def flush_inline() -> None:
        if inline_buf:
            t = _clean_ws("".join(inline_buf))
            if t:
                out_blocks.append(t)
            inline_buf.clear()

    for ch in node.children:
        if isinstance(ch, Tag) and (ch.name or "").lower() in block_tags:
            flush_inline()
            if (ch.name or "").lower() == "hr":
                out_blocks.append("---")
            else:
                _node_to_md(ch, base_url, out_blocks)
        else:
            inline_buf.append(_inline_md(ch, base_url))
    flush_inline()


def html_nodes_to_markdown(nodes: Sequence[Tag | NavigableString], base_url: str = "") -> str:
    """Convert a sequence of HTML DOM nodes to clean Markdown paragraphs/blocks."""
    blocks: List[str] = []
    for n in nodes:
        _node_to_md(n, base_url, blocks)
    return "\n\n".join(b for b in blocks if b.strip()).strip()


def _unique_slug(prefix: str, title: str, seen: Set[str]) -> str:
    base = f"{prefix}-{_slugify(title)}"
    cand = base
    n = 2
    while cand in seen:
        cand = f"{base}-{n}"
        n += 1
    seen.add(cand)
    return cand


def _flatten_section_elements(root: Tag, split_tags: Set[str]) -> List[Tag | NavigableString]:
    """Flatten wrapper divs/sections so top-level heading splits capture nested chapters."""
    items: List[Tag | NavigableString] = []
    for ch in root.children:
        if isinstance(ch, Tag):
            name = (ch.name or "").lower()
            if name in ("script", "style", "noscript", "nav", "header", "footer"):
                continue
            classes = set(ch.get("class") or [])
            if classes & {"mw-editsection", "navbox", "vertical-navbox", "toc"} or ch.get("id") == "toc":
                continue
            if name in split_tags:
                items.append(ch)
            elif name in ("div", "section", "main", "article") and ch.find(list(split_tags)):
                items.extend(_flatten_section_elements(ch, split_tags))
            else:
                items.append(ch)
        elif isinstance(ch, NavigableString) and _clean_ws(str(ch)):
            items.append(ch)
    return items


def parse_pine64_full_html(html: str, updated_at: str = "") -> List[DocEntry]:
    """Parse Pine64's official single-page PinePhone Pro documentation into searchable chapters."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style", "noscript", "header", "footer", "nav"]):
        tag.decompose()

    root = soup.find("main") or soup.find("article") or soup.body
    if not isinstance(root, Tag):
        return []

    flat = _flatten_section_elements(root, {"h1", "h2"})
    entries: List[DocEntry] = []
    seen_slugs: Set[str] = set()

    cur_h1 = "PinePhone Pro Documentation"
    cur_title = ""
    cur_id = ""
    cur_nodes: List[Tag | NavigableString] = []
    order = 10

    def flush() -> None:
        nonlocal order
        if not cur_title:
            return
        if cur_title.strip().lower() in _PINE64_FOOTER_TITLES:
            return
        md = html_nodes_to_markdown(cur_nodes, PINE64_FULL_URL)
        if not md:
            return
        cat = "pine64_full"
        low_t = cur_title.lower()
        low_h1 = cur_h1.lower()
        if any(k in low_t for k in ("boot order", "bootloader", "rk2aw", "u-boot", "tow-boot", "levinboot")):
            breadcrumb = f"Pine64 Docs › {cur_h1} › {cur_title}"
        elif "development" in low_h1:
            breadcrumb = f"Pine64 Docs › Development › {cur_title}"
        else:
            breadcrumb = cur_h1 if cur_h1 == cur_title else f"Pine64 Docs › {cur_h1} › {cur_title}"

        url = f"{PINE64_FULL_URL}#{cur_id}" if cur_id else PINE64_FULL_URL
        entries.append(
            DocEntry(
                slug=_unique_slug("pine64", cur_title, seen_slugs),
                category=cat,
                source_name="PINE64 Official Docs",
                source_url=url,
                breadcrumb=breadcrumb,
                title=cur_title,
                summary=_make_summary(md),
                content_md=f"# {cur_title}\n\n{md}",
                sort_order=order,
                updated_at=updated_at,
            )
        )
        order += 10

    for node in flat:
        if isinstance(node, Tag) and (node.name or "").lower() in ("h1", "h2"):
            tag_name = (node.name or "").lower()
            heading_txt = _clean_ws(node.get_text(" ", strip=True))
            if not heading_txt or heading_txt.lower() == "pinephone pro (single page)":
                continue
            flush()
            cur_nodes = []
            if tag_name == "h1":
                cur_h1 = heading_txt
            cur_title = heading_txt
            cur_id = (node.get("id") or "").strip()
        elif cur_title:
            cur_nodes.append(node)

    flush()
    return entries


def parse_pine64_wiki_html(html: str, updated_at: str = "") -> List[DocEntry]:
    """Parse PINE64 Wiki's PinePhone Pro article into modular section entries."""
    soup = BeautifulSoup(html, "html.parser")
    content = soup.find(id="mw-content-text") or soup.body
    if not isinstance(content, Tag):
        return []
    inner = content.find(class_="mw-parser-output")
    root = inner if isinstance(inner, Tag) else content

    for bad in root.select("script, style, .mw-editsection, #toc, .toc, .navbox, .vertical-navbox"):
        bad.decompose()

    flat = _flatten_section_elements(root, {"h2"})
    entries: List[DocEntry] = []
    seen_slugs: Set[str] = set()
    cur_title = "PinePhone Pro Wiki Overview"
    cur_id = ""
    cur_nodes: List[Tag | NavigableString] = []
    order = 1000

    def flush() -> None:
        nonlocal order
        if cur_title.strip().lower() in ("contents", "see also", "external links", "references"):
            return
        md = html_nodes_to_markdown(cur_nodes, PINE64_WIKI_URL)
        if len(md) < 40:
            return
        url = f"{PINE64_WIKI_URL}#{cur_id}" if cur_id else PINE64_WIKI_URL
        entries.append(
            DocEntry(
                slug=_unique_slug("wiki", cur_title, seen_slugs),
                category="wiki_modem",
                source_name="PINE64 Wiki",
                source_url=url,
                breadcrumb=f"PINE64 Wiki › {cur_title}",
                title=f"Wiki: {cur_title}" if cur_title != "PinePhone Pro Wiki Overview" else cur_title,
                summary=_make_summary(md),
                content_md=f"# {cur_title}\n\n{md}",
                sort_order=order,
                updated_at=updated_at,
            )
        )
        order += 10

    for node in flat:
        if isinstance(node, Tag) and (node.name or "").lower() == "h2":
            flush()
            cur_nodes = []
            span = node.find(class_="mw-headline")
            cur_title = _clean_ws((span or node).get_text(" ", strip=True))
            cur_id = ((span.get("id") if isinstance(span, Tag) else "") or node.get("id") or "").strip()
        else:
            cur_nodes.append(node)

    flush()
    return entries


def parse_towboot_html(html: str, updated_at: str = "") -> List[DocEntry]:
    """Parse Tow-Boot PinePhone Pro bootloader documentation page."""
    soup = BeautifulSoup(html, "html.parser")
    for bad in soup.find_all(["script", "style", "nav", "header", "footer"]):
        bad.decompose()
    root = soup.find("main") or soup.find("article") or soup.body
    if not isinstance(root, Tag):
        return []
    md = html_nodes_to_markdown(list(root.children), TOWBOOT_URL)
    if not md:
        return []
    return [
        DocEntry(
            slug="towboot-pinephone-pro",
            category="bootloaders",
            source_name="Tow-Boot Official Docs",
            source_url=TOWBOOT_URL,
            breadcrumb="Bootloaders › Tow-Boot SPI & Recovery",
            title="Tow-Boot on PINE64 PinePhone Pro",
            summary=_make_summary(md),
            content_md=md,
            sort_order=2000,
            updated_at=updated_at,
        )
    ]


def parse_xnux_modem_html(html: str, updated_at: str = "") -> List[DocEntry]:
    """Parse megi's PinePhone EG25-G modem power/USB/wake documentation page."""
    soup = BeautifulSoup(html, "html.parser")
    for bad in soup.find_all(["script", "style", "nav"]):
        bad.decompose()
    root = soup.find("main") or soup.find("article") or soup.body
    if not isinstance(root, Tag):
        return []
    md = html_nodes_to_markdown(list(root.children), XNUX_MODEM_URL)
    if not md:
        return []
    return [
        DocEntry(
            slug="xnux-eg25-modem-power",
            category="wiki_modem",
            source_name="xnux.eu (megi)",
            source_url=XNUX_MODEM_URL,
            breadcrumb="Wiki & Modem › EG25-G Power & Sleep Sequence (megi)",
            title="EG25-G Modem Power, USB & Wake Guide (megi)",
            summary=_make_summary(md),
            content_md=md,
            sort_order=1500,
            updated_at=updated_at,
        )
    ]


def _download_url(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PineDocs/1.0 (PinePhone Pro Offline Reference)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_online_docs(timeout: float = 15.0) -> Tuple[List[DocEntry], List[str]]:
    """Fetch all ungated live documentation sources, returning (entries, warnings)."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    sources = (
        ("PINE64 Official Docs (_full)", PINE64_FULL_URL, parse_pine64_full_html),
        ("PINE64 Wiki (PinePhone Pro)", PINE64_WIKI_URL, parse_pine64_wiki_html),
        ("Tow-Boot Docs", TOWBOOT_URL, parse_towboot_html),
        ("xnux.eu EG25 Modem Docs", XNUX_MODEM_URL, parse_xnux_modem_html),
    )
    entries: List[DocEntry] = []
    warnings: List[str] = []
    for label, url, parser in sources:
        try:
            html = _download_url(url, timeout=timeout)
            parsed = parser(html, updated_at=now_str)
            if not parsed:
                warnings.append(f"{label}: parsed 0 sections")
            else:
                entries.extend(parsed)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            warnings.append(f"{label}: {exc}")
    return entries, warnings

"""Lightweight GTK4 + Pango Markdown renderer tailored for 360px mobile screens."""

from __future__ import annotations

import re
from typing import Callable, List, Tuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[[^\]\n]+\]\([^)\s]+\))"
)


def _highlight_escaped(text: str, find_query: str) -> Tuple[str, int]:
    """Escape plain text for Pango and highlight case-insensitive matches."""
    q = (find_query or "").strip()
    if not q:
        return GLib.markup_escape_text(text), 0
    pattern = re.compile(re.escape(q), re.IGNORECASE)
    out: List[str] = []
    pos = 0
    hits = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            out.append(GLib.markup_escape_text(text[pos : m.start()]))
        out.append(
            '<span background="#b8860b" foreground="#ffffff">'
            + GLib.markup_escape_text(m.group(0))
            + "</span>"
        )
        pos = m.end()
        hits += 1
    if pos < len(text):
        out.append(GLib.markup_escape_text(text[pos:]))
    return "".join(out), hits


def markdown_inline_to_pango(text: str, find_query: str = "") -> Tuple[str, int]:
    """Safely convert inline Markdown (`code`, **bold**, *italic*, [label](url)) to Pango markup."""
    parts: List[str] = []
    total_hits = 0
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            markup, c = _highlight_escaped(text[pos : m.start()], find_query)
            parts.append(markup)
            total_hits += c
        tok = m.group(0)
        if tok.startswith("`") and tok.endswith("`"):
            inner_markup, c = _highlight_escaped(tok[1:-1], find_query)
            parts.append(f'<tt><span background="#232836" foreground="#a6e3a1"> {inner_markup} </span></tt>')
            total_hits += c
        elif tok.startswith("**") and tok.endswith("**"):
            inner_markup, c = _highlight_escaped(tok[2:-2], find_query)
            parts.append(f"<b>{inner_markup}</b>")
            total_hits += c
        elif tok.startswith("*") and tok.endswith("*"):
            inner_markup, c = _highlight_escaped(tok[1:-1], find_query)
            parts.append(f"<i>{inner_markup}</i>")
            total_hits += c
        elif tok.startswith("["):
            lm = re.match(r"^\[([^\]]+)\]\(([^)]+)\)$", tok)
            if lm:
                label_txt, url_txt = lm.group(1), lm.group(2)
                inner_markup, c = _highlight_escaped(label_txt, find_query)
                if url_txt.startswith(("http://", "https://")):
                    safe_url = GLib.markup_escape_text(url_txt)
                    parts.append(f'<a href="{safe_url}">{inner_markup}</a>')
                else:
                    parts.append(f'<span foreground="#89b4fa">{inner_markup}</span>')
                total_hits += c
            else:
                markup, c = _highlight_escaped(tok, find_query)
                parts.append(markup)
                total_hits += c
        pos = m.end()
    if pos < len(text):
        markup, c = _highlight_escaped(text[pos:], find_query)
        parts.append(markup)
        total_hits += c
    return "".join(parts), total_hits


def _make_markup_label(
    markup: str,
    *,
    css_classes: Tuple[str, ...] = ("doc-body",),
    font_scale: float = 1.0,
    xalign: float = 0.0,
    selectable: bool = False,
) -> Gtk.Label:
    lbl = Gtk.Label(xalign=xalign, wrap=True, selectable=selectable)
    lbl.set_wrap_mode(2)  # Pango.WrapMode.WORD_CHAR
    for cls in css_classes:
        lbl.add_css_class(cls)
    if abs(font_scale - 1.0) > 0.02:
        pct = int(round(font_scale * 100))
        markup = f'<span font_size="{pct}%">{markup}</span>'
    lbl.set_markup(markup)
    return lbl


def _split_table_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.replace("\\|", "|").strip() for c in cells]


def _render_table(
    rows: List[List[str]],
    font_scale: float,
    find_query: str,
) -> Tuple[Gtk.Widget, int]:
    hits = 0
    scr = Gtk.ScrolledWindow()
    scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
    scr.set_propagate_natural_height(True)
    scr.add_css_class("doc-table-wrap")

    grid = Gtk.Grid(column_spacing=0, row_spacing=0)
    ncols = max(len(r) for r in rows)
    for r_idx, row in enumerate(rows):
        padded = row + [""] * (ncols - len(row))
        for c_idx, cell_txt in enumerate(padded):
            markup, c = markdown_inline_to_pango(cell_txt, find_query)
            hits += c
            if r_idx == 0:
                markup = f"<b>{markup}</b>"
            cell = Gtk.Label(xalign=0.0, wrap=True)
            cell.set_max_width_chars(36)
            cell.set_markup(
                f'<span font_size="{int(round(font_scale * 92))}%">{markup}</span>'
            )
            cell.add_css_class("doc-th" if r_idx == 0 else ("doc-td-alt" if r_idx % 2 == 1 else "doc-td"))
            grid.attach(cell, c_idx, r_idx, 1, 1)
    scr.set_child(grid)
    return scr, hits


def _render_code_block(
    lang: str,
    code: str,
    font_scale: float,
    find_query: str,
    on_copy: Callable[[str, str], None],
) -> Tuple[Gtk.Widget, int]:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.add_css_class("code-card")

    top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    lang_lbl = Gtk.Label(label=(lang.upper() if lang else "SHELL / CODE"), xalign=0, hexpand=True)
    lang_lbl.add_css_class("code-lang")
    copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Snippet")
    copy_btn.add_css_class("flat")
    copy_btn.connect("clicked", lambda *_a, txt=code: on_copy(txt, "Snippet copied"))
    top.append(lang_lbl)
    top.append(copy_btn)
    box.append(top)

    scr = Gtk.ScrolledWindow()
    scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
    scr.set_propagate_natural_height(True)
    markup, hits = _highlight_escaped(code, find_query)
    code_lbl = Gtk.Label(xalign=0.0, selectable=True)
    code_lbl.add_css_class("code-body")
    code_lbl.set_markup(f'<span font_size="{int(round(font_scale * 92))}%">{markup}</span>')
    scr.set_child(code_lbl)
    box.append(scr)
    return box, hits


def render_markdown_into(
    container: Gtk.Box,
    md: str,
    *,
    font_scale: float = 1.0,
    find_query: str = "",
    on_copy: Callable[[str, str], None],
) -> int:
    """Populate a vertical Gtk.Box with native widgets rendered from Markdown. Returns find hit count."""
    ch = container.get_first_child()
    while ch is not None:
        nxt = ch.get_next_sibling()
        container.remove(ch)
        ch = nxt

    total_hits = 0
    lines = md.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        stripped = raw.strip()

        if not stripped:
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^[-*_]{3,}$", stripped):
            container.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            w, c = _render_code_block(lang, "\n".join(code_lines), font_scale, find_query, on_copy)
            container.append(w)
            total_hits += c
            continue

        # Headings (# .. ####)
        hm = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            markup, c = markdown_inline_to_pango(hm.group(2).strip(), find_query)
            cls = f"doc-h{lvl}"
            container.append(_make_markup_label(markup, css_classes=(cls,), font_scale=font_scale, selectable=True))
            total_hits += c
            i += 1
            continue

        # Markdown table
        if "|" in stripped and i + 1 < n and re.match(r"^\|?\s*:?-{2,}:?\s*(\||$)", lines[i + 1].strip()):
            t_rows: List[List[str]] = [_split_table_row(stripped)]
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                t_rows.append(_split_table_row(lines[i]))
                i += 1
            w, c = _render_table(t_rows, font_scale, find_query)
            container.append(w)
            total_hits += c
            continue

        # Blockquote / Alert
        if stripped.startswith(">"):
            q_lines: List[str] = []
            alert_kind = "note"
            while i < n and lines[i].strip().startswith(">"):
                ln = lines[i].strip()[1:].strip()
                am = re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", ln, re.IGNORECASE)
                if am:
                    alert_kind = am.group(1).lower()
                    rest = am.group(2).strip()
                    q_lines.append(f"**{am.group(1).upper()}**" + (f": {rest}" if rest else ""))
                elif ln:
                    q_lines.append(ln)
                i += 1
            if q_lines:
                callout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                callout.add_css_class("doc-callout")
                if alert_kind in ("warning", "caution"):
                    callout.add_css_class("doc-callout-warn")
                markup, c = markdown_inline_to_pango("\n".join(q_lines), find_query)
                callout.append(_make_markup_label(markup, css_classes=("doc-body",), font_scale=font_scale, selectable=True))
                container.append(callout)
                total_hits += c
            continue

        # Bullet / numbered list item block
        if re.match(r"^(\s*[-*+]|\s*\d+\.)\s+", raw):
            lst_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            while i < n and re.match(r"^(\s*[-*+]|\s*\d+\.)\s+", lines[i]):
                lm = re.match(r"^(\s*)([-*+]|\d+\.)\s+(.*)$", lines[i])
                if lm:
                    indent_sp = len(lm.group(1))
                    marker = "•" if lm.group(2) in ("-", "*", "+") else lm.group(2)
                    body_txt = lm.group(3).strip()
                    i += 1
                    # Continuation lines
                    while i < n and lines[i].strip() and not re.match(r"^(\s*[-*+]|\s*\d+\.|#{1,4}\s|```|>|\|)", lines[i]):
                        body_txt += " " + lines[i].strip()
                        i += 1
                    row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, margin_start=min(24, indent_sp * 6))
                    m_lbl = Gtk.Label(label=marker, xalign=0.0, yalign=0.0)
                    m_lbl.add_css_class("doc-bullet")
                    markup, c = markdown_inline_to_pango(body_txt, find_query)
                    t_lbl = _make_markup_label(markup, css_classes=("doc-body",), font_scale=font_scale, selectable=True)
                    t_lbl.set_hexpand(True)
                    row_box.append(m_lbl)
                    row_box.append(t_lbl)
                    lst_box.append(row_box)
                    total_hits += c
                else:
                    i += 1
            container.append(lst_box)
            continue

        # Standard paragraph
        para_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if not nxt or nxt.startswith(("#", "```", ">", "- ", "* ", "+ ")) or re.match(r"^(\d+\.\s+|[-*_]{3,}$)", nxt):
                break
            if "|" in nxt and i + 1 < n and re.match(r"^\|?\s*:?-{2,}:?\s*(\||$)", lines[i + 1].strip()):
                break
            para_lines.append(nxt)
            i += 1
        markup, c = markdown_inline_to_pango(" ".join(para_lines), find_query)
        container.append(_make_markup_label(markup, css_classes=("doc-body",), font_scale=font_scale, selectable=True))
        total_hits += c

    return total_hits

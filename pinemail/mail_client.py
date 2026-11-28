"""Pure-stdlib IMAP4, SMTP, MIME, and lightweight HTML-to-text mail engine."""

from __future__ import annotations

import email
import email.policy
import html
import imaplib
import mimetypes
import os
import re
import smtplib
import ssl
from email.header import decode_header
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import MailAccount
from .db import MailDatabase

_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")
_UIDVALIDITY_RE = re.compile(rb"UIDVALIDITY\s+(\d+)")
_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+"?(?P<delim>[^"\s]+)"?\s+(?P<name>.+)$')


class _PlainTextHTMLParser(HTMLParser):
    """Lightweight HTML-to-text converter with zero external dependencies."""

    _SKIP_TAGS = {"script", "style", "head", "title", "meta", "link"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "blockquote", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: List[str] = []
        self._skip_depth = 0
        self._link_href: Optional[str] = None
        self._link_text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "br":
            self._chunks.append("\n")
        elif t == "li":
            self._chunks.append("\n• ")
        elif t in self._BLOCK_TAGS:
            self._chunks.append("\n")
        elif t == "td":
            self._chunks.append("  ")
        elif t == "a":
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            if href and href.startswith(("http://", "https://", "mailto:")):
                self._link_href = href
                self._link_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in self._BLOCK_TAGS:
            self._chunks.append("\n")
        elif t == "a" and self._link_href:
            label = "".join(self._link_text).strip()
            if self._link_href not in label:
                self._chunks.append(f" [{self._link_href}]")
            self._link_href = None
            self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        text = re.sub(r"[ \t\r\f\v]+", " ", data)
        self._chunks.append(text)
        if self._link_href is not None:
            self._link_text.append(text)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [line.strip() for line in raw.splitlines()]
        collapsed = "\n".join(lines)
        collapsed = re.sub(r"\n{3,}", "\n\n", collapsed)
        return collapsed.strip()


def html_to_text(html_body: str) -> str:
    """Convert an HTML email body into readable wrapped plain text."""
    if not html_body:
        return ""
    parser = _PlainTextHTMLParser()
    parser.feed(html_body)
    parser.close()
    return parser.get_text()


def decode_mime_words(value: Optional[str]) -> str:
    """Decode RFC 2047 encoded email header strings safely."""
    if not value:
        return ""
    parts: List[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _parse_address(raw_header: str) -> Tuple[str, str]:
    decoded = decode_mime_words(raw_header)
    addrs = getaddresses([decoded])
    if not addrs:
        return decoded, ""
    name, addr = addrs[0]
    display = name.strip() or addr.strip() or decoded
    return display, addr.strip()


def _parse_timestamp(date_header: str) -> Tuple[float, str]:
    if not date_header:
        return 0.0, ""
    try:
        dt = parsedate_to_datetime(date_header)
        if dt is None:
            return 0.0, date_header
        ts = dt.timestamp()
        local_dt = dt.astimezone() if dt.tzinfo else dt
        return ts, local_dt.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return 0.0, date_header[:24]


def _make_snippet(text: str, max_len: int = 120) -> str:
    compact = re.sub(r"\s+", " ", (text or "")).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 1].rstrip() + "…"


def parse_rfc822_message(
    raw_bytes: bytes,
    account_id: str,
    folder: str,
    uid: int,
    flags: Optional[List[str]] = None,
    headers_only: bool = False,
) -> Dict[str, Any]:
    """Parse raw RFC 822 bytes (or header bytes) into a DB-ready message dict."""
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    subject = decode_mime_words(msg.get("Subject")) or "(No subject)"
    sender, sender_email = _parse_address(msg.get("From", ""))
    recipients = decode_mime_words(msg.get("To", ""))
    cc = decode_mime_words(msg.get("Cc", ""))
    message_id = (msg.get("Message-ID") or "").strip()
    ts, date_str = _parse_timestamp(msg.get("Date", ""))

    body_text = ""
    attachments: List[Dict[str, Any]] = []
    snippet = ""

    if not headers_only:
        plain_parts: List[str] = []
        html_parts: List[str] = []
        part_index = 0
        if msg.is_multipart():
            for part in msg.walk():
                if part.is_multipart():
                    continue
                ctype = (part.get_content_type() or "").lower()
                disp = (part.get_content_disposition() or "").lower()
                filename = decode_mime_words(part.get_filename())
                payload = part.get_payload(decode=True) or b""
                if disp == "attachment" or (filename and disp != "inline"):
                    attachments.append(
                        {
                            "index": part_index,
                            "filename": filename or f"attachment-{part_index}.bin",
                            "content_type": ctype,
                            "size": len(payload),
                        }
                    )
                elif ctype == "text/plain" and disp != "attachment":
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        plain_parts.append(payload.decode(charset, errors="replace"))
                    except LookupError:
                        plain_parts.append(payload.decode("utf-8", errors="replace"))
                elif ctype == "text/html" and disp != "attachment":
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        html_parts.append(payload.decode(charset, errors="replace"))
                    except LookupError:
                        html_parts.append(payload.decode("utf-8", errors="replace"))
                elif filename:
                    attachments.append(
                        {
                            "index": part_index,
                            "filename": filename,
                            "content_type": ctype,
                            "size": len(payload),
                        }
                    )
                part_index += 1
        else:
            ctype = (msg.get_content_type() or "").lower()
            payload = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

        if plain_parts:
            body_text = "\n\n".join(p.strip() for p in plain_parts if p.strip())
        elif html_parts:
            body_text = html_to_text("\n".join(html_parts))
        snippet = _make_snippet(body_text or subject)

    return {
        "account_id": account_id,
        "folder": folder,
        "uid": int(uid),
        "message_id": message_id,
        "subject": subject,
        "sender": sender,
        "sender_email": sender_email,
        "recipients": recipients,
        "cc": cc,
        "date_str": date_str,
        "timestamp": ts,
        "flags": list(flags or []),
        "snippet": snippet,
        "body_text": body_text,
        "has_attachments": bool(attachments),
        "attachments": attachments,
        "body_fetched": not headers_only,
    }


def extract_attachment_bytes(raw_bytes: bytes, part_index: int) -> Tuple[str, bytes]:
    """Extract the bytes and filename of the Nth non-multipart MIME leaf."""
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    idx = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        if idx == part_index:
            filename = decode_mime_words(part.get_filename()) or f"attachment-{idx}.bin"
            payload = part.get_payload(decode=True) or b""
            return os.path.basename(filename), payload
        idx += 1
    raise ValueError(f"Attachment part {part_index} not found.")


def _quote_mailbox(mailbox: str) -> str:
    escaped = mailbox.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _nice_folder_name(raw_name: str) -> str:
    clean = raw_name.strip().strip('"')
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    elif "." in clean and clean.upper().startswith("INBOX."):
        clean = clean.split(".", 1)[1]
    return clean or raw_name


class MailClient:
    """Stateless-per-call IMAP + SMTP client backed by MailDatabase."""

    TIMEOUT = 20

    @classmethod
    def _connect_imap(cls, account: MailAccount) -> imaplib.IMAP4:
        ctx = ssl.create_default_context()
        if account.imap_security == "ssl":
            conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                account.imap_host,
                int(account.imap_port),
                ssl_context=ctx,
                timeout=cls.TIMEOUT,
            )
        else:
            conn = imaplib.IMAP4(
                account.imap_host,
                int(account.imap_port),
                timeout=cls.TIMEOUT,
            )
            conn.starttls(ssl_context=ctx)
        conn.login(account.username or account.email, account.password)
        return conn

    @classmethod
    def _connect_smtp(cls, account: MailAccount) -> smtplib.SMTP:
        ctx = ssl.create_default_context()
        if account.smtp_security == "ssl":
            srv: smtplib.SMTP = smtplib.SMTP_SSL(
                account.smtp_host,
                int(account.smtp_port),
                context=ctx,
                timeout=cls.TIMEOUT,
            )
            srv.ehlo()
        else:
            srv = smtplib.SMTP(
                account.smtp_host,
                int(account.smtp_port),
                timeout=cls.TIMEOUT,
            )
            srv.ehlo()
            srv.starttls(context=ctx)
            srv.ehlo()
        srv.login(account.username or account.email, account.password)
        return srv

    @classmethod
    def test_connection(cls, account: MailAccount) -> str:
        """Verify IMAP login and, if configured, SMTP login."""
        imap = cls._connect_imap(account)
        try:
            imap.select("INBOX", readonly=True)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        if account.smtp_host:
            smtp = cls._connect_smtp(account)
            try:
                smtp.noop()
            finally:
                try:
                    smtp.quit()
                except Exception:
                    pass
        return "IMAP and SMTP login succeeded."

    @classmethod
    def fetch_folders(cls, account: MailAccount, db: MailDatabase) -> List[Dict[str, Any]]:
        """List server IMAP folders and store them in SQLite."""
        imap = cls._connect_imap(account)
        try:
            typ, data = imap.list()
            if typ != "OK" or not data:
                return db.get_folders(account.id)
            seen: List[str] = []
            for raw in data:
                if not isinstance(raw, (bytes, bytearray)):
                    continue
                line = raw.decode("utf-8", errors="replace")
                m = _LIST_RE.match(line)
                if not m:
                    continue
                flags = m.group("flags")
                if "\\Noselect" in flags:
                    continue
                name = m.group("name").strip()
                if name.startswith('"') and name.endswith('"'):
                    name = name[1:-1].replace('\\"', '"')
                if name not in seen:
                    seen.append(name)

            # Query unread count safely per folder
            for name in seen:
                unread_cnt = None
                total_cnt = None
                try:
                    st_typ, st_data = imap.status(_quote_mailbox(name), "(MESSAGES UNSEEN)")
                    if st_typ == "OK" and st_data and isinstance(st_data[0], bytes):
                        txt = st_data[0].decode("ascii", errors="ignore")
                        m_tot = re.search(r"MESSAGES\s+(\d+)", txt)
                        m_un = re.search(r"UNSEEN\s+(\d+)", txt)
                        if m_tot:
                            total_cnt = int(m_tot.group(1))
                        if m_un:
                            unread_cnt = int(m_un.group(1))
                except Exception:
                    pass
                db.set_folder_meta(
                    account.id,
                    name,
                    _nice_folder_name(name),
                    unread_count=unread_cnt,
                    total_count=total_cnt,
                )
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        return cls._sort_folders(db.get_folders(account.id))

    @staticmethod
    def _sort_folders(folders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        priority = {"inbox": 0, "sent": 1, "drafts": 2, "archive": 3, "junk": 4, "spam": 4, "trash": 5}
        return sorted(
            folders,
            key=lambda f: (priority.get(f["display_name"].lower(), 10), f["display_name"].lower()),
        )

    @classmethod
    def sync_folder(
        cls,
        account: MailAccount,
        folder: str,
        db: MailDatabase,
        limit: int = 60,
    ) -> List[Dict[str, Any]]:
        """Incrementally sync message headers for the newest `limit` UIDs in `folder`."""
        imap = cls._connect_imap(account)
        try:
            typ, sel_data = imap.select(_quote_mailbox(folder), readonly=True)
            if typ != "OK":
                raise RuntimeError(f"Could not open folder '{folder}'.")

            uidvalidity = 0
            for resp in imap.response("UIDVALIDITY")[1] or []:
                if isinstance(resp, bytes) and resp.isdigit():
                    uidvalidity = int(resp)
                    break
            if uidvalidity == 0:
                for item in sel_data or []:
                    if isinstance(item, bytes):
                        m = _UIDVALIDITY_RE.search(item)
                        if m:
                            uidvalidity = int(m.group(1))

            old_validity = db.get_folder_uidvalidity(account.id, folder)
            if uidvalidity and old_validity and uidvalidity != old_validity:
                db.clear_folder_messages(account.id, folder)

            styp, sdata = imap.uid("SEARCH", None, "ALL")
            if styp != "OK" or not sdata:
                db.set_folder_meta(account.id, folder, _nice_folder_name(folder), uidvalidity, 0, 0)
                return []

            all_uids = [int(tok) for tok in sdata[0].split() if tok.isdigit()]
            window_uids = all_uids[-limit:] if len(all_uids) > limit else list(all_uids)
            db.prune_missing_uids(account.id, folder, all_uids)

            cached_uids = db.get_cached_uids(account.id, folder)
            missing_uids = [u for u in window_uids if u not in cached_uids]

            parsed_rows: List[Dict[str, Any]] = []
            # Fetch new message headers in compact batches
            batch_size = 25
            for idx in range(0, len(missing_uids), batch_size):
                chunk = missing_uids[idx : idx + batch_size]
                uid_set = ",".join(str(u) for u in chunk)
                ftyp, fdata = imap.uid(
                    "FETCH",
                    uid_set,
                    "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID CONTENT-TYPE)])",
                )
                if ftyp != "OK" or not fdata:
                    continue
                for item in fdata:
                    if not isinstance(item, tuple) or len(item) < 2:
                        continue
                    meta_bytes, hdr_bytes = item[0], item[1]
                    if not isinstance(meta_bytes, bytes) or not isinstance(hdr_bytes, bytes):
                        continue
                    m_uid = _UID_RE.search(meta_bytes)
                    if not m_uid:
                        continue
                    uid = int(m_uid.group(1))
                    m_flags = _FLAGS_RE.search(meta_bytes)
                    flags = (
                        m_flags.group(1).decode("ascii", errors="ignore").split()
                        if m_flags
                        else []
                    )
                    parsed_rows.append(
                        parse_rfc822_message(
                            hdr_bytes,
                            account.id,
                            folder,
                            uid,
                            flags=flags,
                            headers_only=True,
                        )
                    )

            if parsed_rows:
                db.upsert_messages(parsed_rows)

            # Refresh flags on the current window so Seen/Flagged changes stay synced
            if window_uids:
                uid_set = ",".join(str(u) for u in window_uids)
                ftyp, fdata = imap.uid("FETCH", uid_set, "(UID FLAGS)")
                if ftyp == "OK" and fdata:
                    for item in fdata:
                        raw_meta = item[0] if isinstance(item, tuple) else item
                        if not isinstance(raw_meta, bytes):
                            continue
                        m_uid = _UID_RE.search(raw_meta)
                        m_flags = _FLAGS_RE.search(raw_meta)
                        if m_uid and m_flags:
                            flags = m_flags.group(1).decode("ascii", errors="ignore").split()
                            db.update_message_flags(account.id, folder, int(m_uid.group(1)), flags)

            msgs = db.get_messages(account.id, folder, limit=max(limit, 120))
            unread_cnt = sum(1 for m in msgs if m.get("unread"))
            db.set_folder_meta(
                account.id,
                folder,
                _nice_folder_name(folder),
                uidvalidity=uidvalidity,
                unread_count=unread_cnt,
                total_count=len(all_uids),
            )
            return msgs
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @classmethod
    def fetch_message_body(
        cls,
        account: MailAccount,
        folder: str,
        uid: int,
        db: MailDatabase,
        mark_seen: bool = True,
    ) -> Dict[str, Any]:
        """Download full message body and attachment metadata via BODY.PEEK[]."""
        imap = cls._connect_imap(account)
        try:
            typ, _ = imap.select(_quote_mailbox(folder), readonly=not mark_seen)
            if typ != "OK":
                raise RuntimeError(f"Could not open folder '{folder}'.")
            ftyp, fdata = imap.uid("FETCH", str(uid), "(UID FLAGS BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                raise RuntimeError("Failed to download message body.")
            raw_msg = None
            flags: List[str] = []
            for item in fdata:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                    raw_msg = item[1]
                    m_flags = _FLAGS_RE.search(item[0])
                    if m_flags:
                        flags = m_flags.group(1).decode("ascii", errors="ignore").split()
                    break
            if raw_msg is None:
                raise RuntimeError("Empty response from IMAP server.")

            parsed = parse_rfc822_message(
                raw_msg,
                account.id,
                folder,
                uid,
                flags=flags,
                headers_only=False,
            )
            if mark_seen and "\\Seen" not in parsed["flags"]:
                try:
                    imap.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Seen)")
                    parsed["flags"].append("\\Seen")
                except Exception:
                    pass
            db.upsert_messages([parsed])
            return db.get_message(account.id, folder, uid) or parsed
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @classmethod
    def save_attachment(
        cls,
        account: MailAccount,
        folder: str,
        uid: int,
        part_index: int,
        dest_dir: Path,
    ) -> Path:
        """Download full RFC822 message and extract the requested attachment."""
        imap = cls._connect_imap(account)
        try:
            typ, _ = imap.select(_quote_mailbox(folder), readonly=True)
            if typ != "OK":
                raise RuntimeError(f"Could not open folder '{folder}'.")
            ftyp, fdata = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                raise RuntimeError("Could not download attachment from server.")
            raw_msg = None
            for item in fdata:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                    raw_msg = item[1]
                    break
            if raw_msg is None:
                raise RuntimeError("Message payload not returned.")
        finally:
            try:
                imap.logout()
            except Exception:
                pass

        filename, payload = extract_attachment_bytes(raw_msg, part_index)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / filename
        stem = out_path.stem
        suffix = out_path.suffix
        counter = 1
        while out_path.exists():
            out_path = dest_dir / f"{stem}_{counter}{suffix}"
            counter += 1
        out_path.write_bytes(payload)
        return out_path

    @classmethod
    def set_seen(
        cls,
        account: MailAccount,
        folder: str,
        uid: int,
        seen: bool,
        db: MailDatabase,
    ) -> List[str]:
        imap = cls._connect_imap(account)
        try:
            imap.select(_quote_mailbox(folder), readonly=False)
            op = "+FLAGS.SILENT" if seen else "-FLAGS.SILENT"
            imap.uid("STORE", str(uid), op, r"(\Seen)")
        finally:
            try:
                imap.logout()
            except Exception:
                pass

        msg = db.get_message(account.id, folder, uid)
        flags = list(msg.get("flags", [])) if msg else []
        if seen and "\\Seen" not in flags:
            flags.append("\\Seen")
        elif not seen and "\\Seen" in flags:
            flags = [f for f in flags if f != "\\Seen"]
        db.update_message_flags(account.id, folder, uid, flags)
        return flags

    @classmethod
    def delete_message(
        cls,
        account: MailAccount,
        folder: str,
        uid: int,
        db: MailDatabase,
    ) -> None:
        imap = cls._connect_imap(account)
        try:
            imap.select(_quote_mailbox(folder), readonly=False)
            imap.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Deleted)")
            imap.expunge()
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        db.delete_message(account.id, folder, uid)

    @classmethod
    def send_message(
        cls,
        account: MailAccount,
        to_addrs: str,
        subject: str,
        body_text: str,
        cc_addrs: str = "",
        attachments: Optional[List[Path]] = None,
        in_reply_to: str = "",
        references: str = "",
    ) -> None:
        """Compose and transmit an email via SMTP, then append a copy to Sent."""
        msg = EmailMessage()
        from_header = f"{account.name} <{account.email}>" if account.name else account.email
        msg["From"] = from_header
        msg["To"] = to_addrs
        if cc_addrs.strip():
            msg["Cc"] = cc_addrs.strip()
        msg["Subject"] = subject.strip() or "(No subject)"
        msg["Date"] = formatdate(localtime=True)
        domain = account.email.split("@", 1)[1] if "@" in account.email else "pinephone.local"
        msg["Message-ID"] = make_msgid(domain=domain)
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        if references:
            msg["References"] = references

        msg.set_content(body_text or "")

        for att_path in attachments or []:
            ctype, encoding = mimetypes.guess_type(str(att_path))
            if ctype is None or encoding is not None:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            msg.add_attachment(
                att_path.read_bytes(),
                maintype=maintype,
                subtype=subtype,
                filename=att_path.name,
            )

        smtp = cls._connect_smtp(account)
        try:
            smtp.send_message(msg)
        finally:
            try:
                smtp.quit()
            except Exception:
                pass

        # Best-effort IMAP Sent folder append
        if account.imap_host:
            try:
                imap = cls._connect_imap(account)
                try:
                    sent_box = cls._find_sent_folder(imap)
                    if sent_box:
                        imap.append(
                            _quote_mailbox(sent_box),
                            r"(\Seen)",
                            None,
                            msg.as_bytes(),
                        )
                finally:
                    try:
                        imap.logout()
                    except Exception:
                        pass
            except Exception:
                pass

    @staticmethod
    def _find_sent_folder(imap: imaplib.IMAP4) -> Optional[str]:
        typ, data = imap.list()
        if typ != "OK" or not data:
            return None
        fallback = None
        for raw in data:
            if not isinstance(raw, bytes):
                continue
            line = raw.decode("utf-8", errors="replace")
            m = _LIST_RE.match(line)
            if not m:
                continue
            flags = m.group("flags")
            name = m.group("name").strip().strip('"')
            if "\\Sent" in flags:
                return name
            if fallback is None and name.lower().endswith("sent"):
                fallback = name
        return fallback

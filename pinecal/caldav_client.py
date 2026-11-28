"""Nextcloud CalDAV protocol client, iCalendar VEVENT serializer, and RRULE expander."""

from __future__ import annotations

import datetime as dt
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import icalendar
import requests
from dateutil.rrule import rrulestr

from .config import CalDAVConfig, normalize_server_url
from .db import CalendarDatabase

DAV_NS = "DAV:"
CAL_NS = "urn:ietf:params:xml:ns:caldav"
CS_NS = "http://calendarserver.org/ns/"
APPLE_NS = "http://apple.com/ns/ical/"

NS = {
    "d": DAV_NS,
    "c": CAL_NS,
    "cs": CS_NS,
    "ic": APPLE_NS,
}

PROPFIND_PRINCIPAL = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:">
  <d:prop>
    <d:current-user-principal />
  </d:prop>
</d:propfind>"""

PROPFIND_HOME = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <c:calendar-home-set />
  </d:prop>
</d:propfind>"""

PROPFIND_CALENDARS = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/" xmlns:ic="http://apple.com/ns/ical/">
  <d:prop>
    <d:resourcetype />
    <d:displayname />
    <cs:getctag />
    <ic:calendar-color />
    <c:supported-calendar-component-set />
  </d:prop>
</d:propfind>"""

REPORT_VEVENTS = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <d:getetag />
    <c:calendar-data />
  </d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT" />
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""


def _resolve_url(base_url: str, href: str) -> str:
    if href.startswith(("http://", "https://")):
        return href
    parsed = urllib.parse.urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if href.startswith("/"):
        return origin + href
    return urllib.parse.urljoin(base_url.rstrip("/") + "/", href)


def _normalize_color(raw: Optional[str]) -> str:
    txt = (raw or "").strip()
    if txt.startswith("#") and len(txt) in (7, 9):
        return txt[:7]
    return "#3584e4"


def parse_propfind_calendars(xml_bytes: bytes) -> List[Dict[str, str]]:
    """Parse WebDAV Depth:1 PROPFIND XML into a list of calendar descriptors."""
    root = ET.fromstring(xml_bytes)
    results: List[Dict[str, str]] = []
    for resp in root.findall("d:response", NS):
        href_el = resp.find("d:href", NS)
        if href_el is None or not href_el.text:
            continue
        href = href_el.text.strip()
        for propstat in resp.findall("d:propstat", NS):
            status_el = propstat.find("d:status", NS)
            if status_el is not None and "200" not in (status_el.text or ""):
                continue
            prop = propstat.find("d:prop", NS)
            if prop is None:
                continue
            rt = prop.find("d:resourcetype", NS)
            if rt is None or rt.find("c:calendar", NS) is None:
                continue

            # Skip VTODO-only task lists if explicitly declared without VEVENT
            comp_set = prop.find("c:supported-calendar-component-set", NS)
            if comp_set is not None:
                comps = [el.attrib.get("name", "") for el in comp_set.findall("c:comp", NS)]
                if comps and "VEVENT" not in comps:
                    continue

            name_el = prop.find("d:displayname", NS)
            ctag_el = prop.find("cs:getctag", NS)
            color_el = prop.find("ic:calendar-color", NS)
            display = (name_el.text or "").strip() if name_el is not None else ""
            if not display:
                display = href.rstrip("/").rsplit("/", 1)[-1] or "Calendar"
            results.append(
                {
                    "href": href,
                    "displayname": display,
                    "color": _normalize_color(color_el.text if color_el is not None else None),
                    "ctag": (ctag_el.text or "").strip() if ctag_el is not None else "",
                }
            )
    return results


def parse_calendar_report(xml_bytes: bytes) -> List[Dict[str, Any]]:
    """Parse CalDAV REPORT XML responses and decode each VEVENT."""
    root = ET.fromstring(xml_bytes)
    events: List[Dict[str, Any]] = []
    for resp in root.findall("d:response", NS):
        href_el = resp.find("d:href", NS)
        href = href_el.text.strip() if (href_el is not None and href_el.text) else ""
        for propstat in resp.findall("d:propstat", NS):
            status_el = propstat.find("d:status", NS)
            if status_el is not None and "200" not in (status_el.text or ""):
                continue
            prop = propstat.find("d:prop", NS)
            if prop is None:
                continue
            etag_el = prop.find("d:getetag", NS)
            cdata_el = prop.find("c:calendar-data", NS)
            if cdata_el is None or not cdata_el.text:
                continue
            etag = (etag_el.text or "").strip().strip('"') if etag_el is not None else ""
            events.extend(parse_ics_vevents(cdata_el.text, href=href, etag=etag))
    return events


def _to_local_naive(value: Any) -> Tuple[dt.datetime, bool]:
    """Normalize an icalendar date or datetime into local naive datetime + all_day flag."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            local = value.astimezone().replace(tzinfo=None)
        else:
            local = value
        return local, False
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time(0, 0)), True
    raise ValueError(f"Unsupported date value: {value!r}")


def parse_ics_vevents(ics_text: str, href: str = "", etag: str = "") -> List[Dict[str, Any]]:
    """Extract normalized VEVENT dictionaries from an iCalendar payload."""
    cal = icalendar.Calendar.from_ical(ics_text)
    items: List[Dict[str, Any]] = []
    for comp in cal.walk("VEVENT"):
        uid = str(comp.get("UID") or uuid.uuid4().hex)
        dtstart_prop = comp.get("DTSTART")
        if dtstart_prop is None:
            continue
        start_dt, all_day = _to_local_naive(dtstart_prop.dt)

        dtend_prop = comp.get("DTEND")
        if dtend_prop is not None:
            end_dt, _ = _to_local_naive(dtend_prop.dt)
        else:
            dur_prop = comp.get("DURATION")
            if dur_prop is not None:
                end_dt = start_dt + dur_prop.dt
            else:
                end_dt = start_dt + (dt.timedelta(days=1) if all_day else dt.timedelta(hours=1))

        rrule_prop = comp.get("RRULE")
        rrule_str = rrule_prop.to_ical().decode("utf-8") if rrule_prop is not None else ""

        ex_list: List[str] = []
        raw_ex = comp.get("EXDATE")
        if raw_ex is not None:
            ex_items = raw_ex if isinstance(raw_ex, list) else [raw_ex]
            for ex in ex_items:
                for d_item in getattr(ex, "dts", []):
                    ex_dt, _ = _to_local_naive(d_item.dt)
                    ex_list.append(ex_dt.isoformat())

        items.append(
            {
                "uid": uid,
                "href": href,
                "etag": etag,
                "summary": str(comp.get("SUMMARY") or "(No title)"),
                "location": str(comp.get("LOCATION") or ""),
                "description": str(comp.get("DESCRIPTION") or ""),
                "dtstart_iso": start_dt.isoformat(),
                "dtend_iso": end_dt.isoformat(),
                "all_day": all_day,
                "rrule": rrule_str,
                "exdates": ",".join(ex_list),
                "raw_ics": ics_text,
            }
        )
    return items


def build_vevent_ics(
    uid: str,
    summary: str,
    start_dt: dt.datetime,
    end_dt: dt.datetime,
    all_day: bool = False,
    location: str = "",
    description: str = "",
    rrule_str: str = "",
) -> str:
    """Serialize a VEVENT into an RFC 5545 VCALENDAR string."""
    cal = icalendar.Calendar()
    cal.add("VERSION", "2.0")
    cal.add("PRODID", "-//PinePhone Pro//PineCal 0.1//EN")

    ev = icalendar.Event()
    ev.add("UID", uid)
    ev.add("DTSTAMP", dt.datetime.now(dt.timezone.utc))
    ev.add("SUMMARY", summary.strip() or "(No title)")

    if all_day:
        ev.add("DTSTART", start_dt.date())
        end_date = end_dt.date()
        if end_date <= start_dt.date():
            end_date = start_dt.date() + dt.timedelta(days=1)
        ev.add("DTEND", end_date)
    else:
        local_tz = dt.datetime.now().astimezone().tzinfo
        s_aware = start_dt.replace(tzinfo=local_tz) if start_dt.tzinfo is None else start_dt
        e_aware = end_dt.replace(tzinfo=local_tz) if end_dt.tzinfo is None else end_dt
        if e_aware <= s_aware:
            e_aware = s_aware + dt.timedelta(minutes=30)
        ev.add("DTSTART", s_aware)
        ev.add("DTEND", e_aware)

    if location.strip():
        ev.add("LOCATION", location.strip())
    if description.strip():
        ev.add("DESCRIPTION", description.strip())
    if rrule_str.strip():
        ev.add("RRULE", icalendar.vRecur.from_ical(rrule_str.strip()))

    cal.add_component(ev)
    return cal.to_ical().decode("utf-8")


def expand_events_in_range(
    events: List[Dict[str, Any]],
    range_start: dt.date,
    range_end: dt.date,
) -> List[Dict[str, Any]]:
    """Expand single and recurring VEVENTs into concrete occurrences in [range_start, range_end]."""
    win_start = dt.datetime.combine(range_start, dt.time.min)
    win_end = dt.datetime.combine(range_end, dt.time.max)
    occurrences: List[Dict[str, Any]] = []

    for ev in events:
        try:
            start_dt = dt.datetime.fromisoformat(ev["dtstart_iso"])
            end_dt = dt.datetime.fromisoformat(ev["dtend_iso"])
        except ValueError:
            continue
        duration = max(end_dt - start_dt, dt.timedelta(minutes=1))
        all_day = bool(ev.get("all_day"))
        rrule_txt = (ev.get("rrule") or "").strip()
        ex_set = set(filter(None, (ev.get("exdates") or "").split(",")))

        if not rrule_txt:
            if end_dt > win_start and start_dt <= win_end:
                occ = dict(ev)
                occ["occ_start"] = start_dt
                occ["occ_end"] = end_dt
                occ["recurring"] = False
                occurrences.append(occ)
            continue

        # Normalize UNTIL in RRULE if present as UTC Z against naive dtstart
        try:
            rule_line = rrule_txt
            if "UNTIL=" in rule_line and rule_line.endswith("Z"):
                # Parse UNTIL safely by converting Z -> local naive or matching dtstart naive
                parts = []
                for tok in rule_line.split(";"):
                    if tok.startswith("UNTIL=") and tok.endswith("Z"):
                        raw_u = tok.split("=", 1)[1][:-1]
                        if "T" in raw_u:
                            u_dt = dt.datetime.strptime(raw_u, "%Y%m%dT%H%M%S").replace(
                                tzinfo=dt.timezone.utc
                            )
                            u_local = u_dt.astimezone().replace(tzinfo=None)
                            tok = f"UNTIL={u_local.strftime('%Y%m%dT%H%M%S')}"
                    parts.append(tok)
                rule_line = ";".join(parts)
            rule = rrulestr(rule_line, dtstart=start_dt)
            search_start = win_start - duration
            for occ_start in rule.between(search_start, win_end, inc=True):
                if occ_start.isoformat() in ex_set:
                    continue
                occ_end = occ_start + duration
                if occ_end > win_start and occ_start <= win_end:
                    occ = dict(ev)
                    occ["occ_start"] = occ_start
                    occ["occ_end"] = occ_end
                    occ["all_day"] = all_day
                    occ["recurring"] = True
                    occurrences.append(occ)
        except Exception:
            if end_dt > win_start and start_dt <= win_end:
                occ = dict(ev)
                occ["occ_start"] = start_dt
                occ["occ_end"] = end_dt
                occ["recurring"] = bool(rrule_txt)
                occurrences.append(occ)

    occurrences.sort(key=lambda o: (o["occ_start"], not bool(o.get("all_day")), o.get("summary", "")))
    return occurrences


class CalDAVClient:
    """Nextcloud CalDAV client over requests + WebDAV XML."""

    TIMEOUT = 20

    @classmethod
    def _session(cls, cfg: CalDAVConfig) -> requests.Session:
        sess = requests.Session()
        sess.auth = (cfg.username, cfg.password)
        sess.headers.update({"User-Agent": "PineCal/0.1 (PinePhone Pro)"})
        return sess

    @classmethod
    def _dav_base(cls, sess: requests.Session, server_url: str) -> str:
        base = normalize_server_url(server_url)
        well_known = f"{base}/.well-known/caldav"
        resp = sess.request(
            "PROPFIND",
            well_known,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            data=PROPFIND_PRINCIPAL,
            allow_redirects=True,
            timeout=cls.TIMEOUT,
        )
        if resp.status_code in (200, 207):
            return resp.url
        if resp.status_code in (401, 403):
            raise PermissionError("Authentication failed (HTTP 401/403). Check Nextcloud username & app password.")
        return f"{base}/remote.php/dav/"

    @classmethod
    def discover_calendars(cls, cfg: CalDAVConfig) -> List[Dict[str, str]]:
        """Discover Nextcloud CalDAV calendars via principal -> calendar-home-set."""
        if not cfg.server_url or not cfg.username or not cfg.password:
            raise ValueError("Server URL, username, and password are required.")

        sess = cls._session(cfg)
        dav_url = cls._dav_base(sess, cfg.server_url)

        r1 = sess.request(
            "PROPFIND",
            dav_url,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            data=PROPFIND_PRINCIPAL,
            timeout=cls.TIMEOUT,
        )
        if r1.status_code in (401, 403):
            raise PermissionError("Nextcloud rejected credentials. Use your username and an App Password.")
        if r1.status_code not in (200, 207):
            raise RuntimeError(f"CalDAV principal lookup failed (HTTP {r1.status_code}).")

        root1 = ET.fromstring(r1.content)
        princ_el = root1.find(".//d:current-user-principal/d:href", NS)
        if princ_el is not None and princ_el.text:
            princ_url = _resolve_url(dav_url, princ_el.text.strip())
        else:
            princ_url = f"{normalize_server_url(cfg.server_url)}/remote.php/dav/principals/users/{urllib.parse.quote(cfg.username)}/"

        r2 = sess.request(
            "PROPFIND",
            princ_url,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            data=PROPFIND_HOME,
            timeout=cls.TIMEOUT,
        )
        if r2.status_code not in (200, 207):
            raise RuntimeError(f"CalDAV home-set lookup failed (HTTP {r2.status_code}).")

        root2 = ET.fromstring(r2.content)
        home_el = root2.find(".//c:calendar-home-set/d:href", NS)
        if home_el is not None and home_el.text:
            home_url = _resolve_url(princ_url, home_el.text.strip())
        else:
            home_url = f"{normalize_server_url(cfg.server_url)}/remote.php/dav/calendars/{urllib.parse.quote(cfg.username)}/"

        r3 = sess.request(
            "PROPFIND",
            home_url,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            data=PROPFIND_CALENDARS,
            timeout=cls.TIMEOUT,
        )
        if r3.status_code not in (200, 207):
            raise RuntimeError(f"Calendar listing failed (HTTP {r3.status_code}).")

        return parse_propfind_calendars(r3.content)

    @classmethod
    def sync_all(cls, cfg: CalDAVConfig, db: CalendarDatabase) -> List[Dict[str, str]]:
        """Discover calendars and fetch all VEVENTs into SQLite."""
        cals = cls.discover_calendars(cfg)
        db.upsert_calendars(cals)
        db.prune_remote_calendars([c["href"] for c in cals])

        sess = cls._session(cfg)
        base = normalize_server_url(cfg.server_url)
        for cal in cals:
            cal_url = _resolve_url(base, cal["href"])
            resp = sess.request(
                "REPORT",
                cal_url,
                headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
                data=REPORT_VEVENTS,
                timeout=cls.TIMEOUT,
            )
            if resp.status_code not in (200, 207):
                raise RuntimeError(f"Calendar sync failed for '{cal['displayname']}' (HTTP {resp.status_code}).")
            events = parse_calendar_report(resp.content)
            db.replace_calendar_events(cal["href"], events)
        return cals

    @classmethod
    def put_event(
        cls,
        cfg: CalDAVConfig,
        calendar_href: str,
        uid: str,
        ics_text: str,
        existing_href: str = "",
    ) -> Tuple[str, str]:
        """Upload or update a VEVENT .ics object via HTTP PUT."""
        base = normalize_server_url(cfg.server_url)
        target_href = existing_href or f"{calendar_href.rstrip('/')}/{uid}.ics"
        url = _resolve_url(base, target_href)

        sess = cls._session(cfg)
        resp = sess.put(
            url,
            headers={"Content-Type": "text/calendar; charset=utf-8"},
            data=ics_text.encode("utf-8"),
            timeout=cls.TIMEOUT,
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(f"Failed to save event to Nextcloud (HTTP {resp.status_code}).")
        etag = (resp.headers.get("ETag") or "").strip().strip('"')
        return target_href, etag

    @classmethod
    def delete_event(cls, cfg: CalDAVConfig, event_href: str) -> None:
        """Delete a VEVENT object from Nextcloud via HTTP DELETE."""
        if not event_href:
            return
        url = _resolve_url(normalize_server_url(cfg.server_url), event_href)
        sess = cls._session(cfg)
        resp = sess.delete(url, timeout=cls.TIMEOUT)
        if resp.status_code not in (200, 204, 404):
            raise RuntimeError(f"Failed to delete event on Nextcloud (HTTP {resp.status_code}).")

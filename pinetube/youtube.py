"""YouTube search, Atom subscription feeds, and RK3399-friendly stream resolution."""

from __future__ import annotations

import re
import shutil
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class VideoItem:
    video_id: str
    title: str
    channel: str = ""
    channel_id: str = ""
    channel_url: str = ""
    duration: int = 0
    view_count: int = 0
    thumbnail_url: str = ""
    published: str = ""
    description: str = ""


def format_published_date(raw: str) -> str:
    """Format YYYYMMDD or relative publish timestamps compactly for mobile cards."""
    text = (raw or "").strip()
    if not text:
        return ""
    if len(text) == 8 and text.isdigit():
        try:
            from datetime import datetime

            dt = datetime.strptime(text, "%Y%m%d")
            return f"{dt.strftime('%b')} {dt.day}, {dt.year}"
        except ValueError:
            return text
    import re

    cleaned = re.sub(r"^(?:Streamed|Premiered)\s+", "", text, flags=re.IGNORECASE)
    replacements = (
        (r"\s*years?\b", "y"),
        (r"\s*months?\b", "mo"),
        (r"\s*weeks?\b", "w"),
        (r"\s*days?\b", "d"),
        (r"\s*hours?\b", "h"),
        (r"\s*minutes?\b", "m"),
    )
    for pattern, suffix in replacements:
        cleaned = re.sub(pattern, suffix, cleaned, flags=re.IGNORECASE)
    return cleaned


@dataclass
class StreamInfo:
    video_id: str
    title: str
    channel: str
    channel_id: str
    channel_url: str
    duration: int
    description: str
    thumbnail_url: str
    video_url: str
    audio_url: str = ""
    http_headers: Dict[str, str] = field(default_factory=dict)
    resolution_label: str = "720p"
    codec_label: str = ""
    is_audio_only: bool = False
    published: str = ""


_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def extract_video_id(text: str) -> Optional[str]:
    """Extract an 11-character YouTube video ID from a URL or bare ID string."""
    raw = (text or "").strip()
    if not raw:
        return None
    if _YT_ID_RE.match(raw):
        return raw

    candidate = raw if "://" in raw else (f"https://{raw}" if raw.startswith(("youtube.", "www.youtube.", "m.youtube.", "youtu.be/", "music.youtube.")) else "")
    if not candidate:
        return None

    parsed = urllib.parse.urlsplit(candidate)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    if host == "youtu.be":
        seg = path.strip("/").split("/")[0]
        return seg if _YT_ID_RE.match(seg) else None

    if "youtube.com" in host or "youtube-nocookie.com" in host:
        qs = urllib.parse.parse_qs(parsed.query)
        v_list = qs.get("v")
        if v_list and _YT_ID_RE.match(v_list[0]):
            return v_list[0]
        for prefix in ("/shorts/", "/embed/", "/live/", "/v/"):
            if path.startswith(prefix):
                seg = path[len(prefix) :].split("/")[0]
                if _YT_ID_RE.match(seg):
                    return seg
    return None


def format_duration(seconds: int | float | None) -> str:
    sec = max(0, int(seconds or 0))
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_views(count: int | None) -> str:
    n = int(count or 0)
    if n <= 0:
        return ""
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B views"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M views"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K views"
    return f"{n} views"


def _pick_thumbnail(entry: dict, video_id: str) -> str:
    thumb = entry.get("thumbnail") or ""
    thumbs = entry.get("thumbnails") or []
    if thumbs and isinstance(thumbs, list):
        # Prefer medium ~320-640px thumbnail to keep memory/network lightweight
        sorted_t = sorted(
            (t for t in thumbs if isinstance(t, dict) and t.get("url")),
            key=lambda t: abs(int(t.get("width") or 360) - 480),
        )
        if sorted_t:
            thumb = sorted_t[0]["url"]
    if not thumb and video_id:
        thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return thumb


def _js_runtime_opts() -> dict:
    node = shutil.which("node")
    if node:
        return {"js_runtimes": {"node": {"path": node}}}
    qjs = shutil.which("qjs")
    if qjs:
        return {"js_runtimes": {"quickjs": {"path": qjs}}}
    return {}


def _fetch_search_published_map(query: str, timeout: float = 4.0) -> Dict[str, str]:
    """Fetch relative publish dates (e.g. '5y ago') for YouTube search results."""
    import json
    import urllib.parse
    import urllib.request

    q = (query or "").strip()
    if not q:
        return {}
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return {}

    idx = html.find("var ytInitialData =")
    if idx < 0:
        idx = html.find('window["ytInitialData"] =')
    if idx < 0:
        return {}
    brace = html.find("{", idx)
    if brace < 0:
        return {}
    try:
        data, _ = json.JSONDecoder().raw_decode(html, brace)
    except Exception:
        return {}

    out: Dict[str, str] = {}
    stack: List[Any] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            vid = node.get("videoId")
            pub_obj = node.get("publishedTimeText")
            if isinstance(vid, str) and isinstance(pub_obj, dict) and vid not in out:
                txt = str(pub_obj.get("simpleText") or "")
                if not txt and isinstance(pub_obj.get("runs"), list):
                    txt = "".join(
                        str(r.get("text") or "")
                        for r in pub_obj["runs"]
                        if isinstance(r, dict)
                    )
                formatted = format_published_date(txt)
                if formatted:
                    out[vid] = formatted
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return out


def search_videos(query: str, limit: int = 18) -> List[VideoItem]:
    """Search YouTube quickly using yt-dlp flat extraction + publish timestamps."""
    from concurrent.futures import ThreadPoolExecutor
    import yt_dlp

    q = (query or "").strip()
    if not q:
        return []
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        **_js_runtime_opts(),
    }
    pub_map: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pub_future = pool.submit(_fetch_search_published_map, q, 4.0)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max(1, min(30, limit))}:{q}", download=False)
        try:
            pub_map = pub_future.result(timeout=4.0)
        except Exception:
            pub_map = {}

    items: List[VideoItem] = []
    for entry in (info or {}).get("entries") or []:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "").strip()
        if not vid:
            continue
        ch_id = str(entry.get("channel_id") or entry.get("uploader_id") or "")
        ch_url = str(entry.get("channel_url") or entry.get("uploader_url") or "")
        published = format_published_date(str(entry.get("upload_date") or "")) or pub_map.get(vid, "")
        items.append(
            VideoItem(
                video_id=vid,
                title=str(entry.get("title") or vid),
                channel=str(entry.get("channel") or entry.get("uploader") or "YouTube"),
                channel_id=ch_id,
                channel_url=ch_url,
                duration=int(entry.get("duration") or 0),
                view_count=int(entry.get("view_count") or 0),
                thumbnail_url=_pick_thumbnail(entry, vid),
                published=published,
            )
        )
    return items


def _describe_codec(vcodec: str, acodec: str, audio_only: bool) -> str:
    if audio_only:
        base = (acodec or "audio").split(".")[0]
        return f"{base} Audio"
    vc = (vcodec or "").lower()
    if vc.startswith("avc") or "h264" in vc:
        return "H.264 HW"
    if vc.startswith("vp9") or vc.startswith("vp09"):
        return "VP9 HW"
    if vc.startswith("vp8"):
        return "VP8 HW"
    return (vcodec or "video").split(".")[0]


def resolve_stream(
    video_id_or_url: str,
    max_height: int = 720,
    audio_only: bool = False,
) -> StreamInfo:
    """Resolve direct playable HTTP stream URL(s), excluding AV1 for RK3399 rkvdec compatibility."""
    import yt_dlp

    vid = extract_video_id(video_id_or_url)
    target = f"https://www.youtube.com/watch?v={vid}" if vid else video_id_or_url

    if audio_only:
        fmt = "bestaudio[ext=webm]/bestaudio[protocol^=m3u8]/bestaudio[ext=m4a]/bestaudio/best"
    elif max_height <= 360:
        fmt = (
            f"bestvideo[height<={max_height}][vcodec^=avc1][protocol^=m3u8]+bestaudio[ext=webm]/"
            f"bestvideo[height<={max_height}][ext=webm][vcodec!^=av01]+bestaudio[ext=webm]/"
            f"best[height<={max_height}][protocol^=m3u8][vcodec!^=av01]/"
            f"best[height<={max_height}][ext=mp4][vcodec!^=av01]/"
            f"bestvideo[height<={max_height}][vcodec^=avc1]+bestaudio/"
            f"best[height<={max_height}][vcodec!^=av01]/best"
        )
    else:
        fmt = (
            f"bestvideo[height<={max_height}][vcodec^=avc1][protocol^=m3u8]+bestaudio[ext=webm]/"
            f"bestvideo[height<={max_height}][ext=webm][vcodec!^=av01]+bestaudio[ext=webm]/"
            f"best[height<={max_height}][protocol^=m3u8][vcodec!^=av01]/"
            f"bestvideo[height<={max_height}][vcodec^=avc1]+bestaudio/"
            f"bestvideo[height<={max_height}][vcodec!^=av01]+bestaudio/"
            f"best[height<={max_height}][vcodec!^=av01]/best"
        )

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "format": fmt,
        **_js_runtime_opts(),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)

    if not isinstance(info, dict):
        raise RuntimeError("No stream information returned by yt-dlp.")

    resolved_vid = str(info.get("id") or vid or "")
    req_fmts = info.get("requested_formats") or []
    headers: Dict[str, str] = {}
    if isinstance(info.get("http_headers"), dict):
        headers.update({str(k): str(v) for k, v in info["http_headers"].items()})

    video_url = ""
    audio_url = ""
    res_label = "Audio" if audio_only else f"{max_height}p"
    codec_label = ""

    if len(req_fmts) >= 2:
        v_fmt = req_fmts[0]
        a_fmt = req_fmts[1]
        video_url = str(v_fmt.get("url") or "")
        audio_url = str(a_fmt.get("url") or "")
        if isinstance(v_fmt.get("http_headers"), dict):
            headers.update({str(k): str(v) for k, v in v_fmt["http_headers"].items()})
        h = int(v_fmt.get("height") or max_height)
        res_label = f"{h}p"
        codec_label = _describe_codec(str(v_fmt.get("vcodec") or ""), str(a_fmt.get("acodec") or ""), False)
    else:
        single = req_fmts[0] if req_fmts else info
        video_url = str(single.get("url") or "")
        if isinstance(single.get("http_headers"), dict):
            headers.update({str(k): str(v) for k, v in single["http_headers"].items()})
        if audio_only or single.get("vcodec") in (None, "none"):
            is_ao = True
            res_label = "Audio"
            codec_label = _describe_codec("", str(single.get("acodec") or ""), True)
            audio_only = is_ao
        else:
            h = int(single.get("height") or info.get("height") or max_height)
            res_label = f"{h}p"
            codec_label = _describe_codec(str(single.get("vcodec") or ""), str(single.get("acodec") or ""), False)

    if not video_url:
        raise RuntimeError("Could not resolve playable media URL.")

    return StreamInfo(
        video_id=resolved_vid,
        title=str(info.get("title") or resolved_vid),
        channel=str(info.get("channel") or info.get("uploader") or "YouTube"),
        channel_id=str(info.get("channel_id") or info.get("uploader_id") or ""),
        channel_url=str(info.get("channel_url") or info.get("uploader_url") or ""),
        duration=int(info.get("duration") or 0),
        description=str(info.get("description") or ""),
        thumbnail_url=_pick_thumbnail(info, resolved_vid),
        video_url=video_url,
        audio_url=audio_url,
        http_headers=headers,
        resolution_label=res_label,
        codec_label=codec_label,
        is_audio_only=audio_only,
        published=format_published_date(str(info.get("upload_date") or "")),
    )


def _fetch_channel_atom(sub: dict, max_items: int) -> List[VideoItem]:
    ch_id = str(sub.get("channel_id") or "").strip()
    ch_name = str(sub.get("channel_name") or ch_id)
    ch_url = str(sub.get("channel_url") or "")
    if not ch_id.startswith("UC"):
        return []

    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={urllib.parse.quote(ch_id)}"
    req = urllib.request.Request(
        feed_url,
        headers={"User-Agent": "Mozilla/5.0 (Linux arm64) PineTube/1.0"},
    )
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        xml_bytes = resp.read(512 * 1024)

    root = ET.fromstring(xml_bytes)
    items: List[VideoItem] = []
    for entry in root.findall("atom:entry", _ATOM_NS)[:max_items]:
        vid_el = entry.find("yt:videoId", _ATOM_NS)
        title_el = entry.find("atom:title", _ATOM_NS)
        pub_el = entry.find("atom:published", _ATOM_NS)
        author_el = entry.find("atom:author/atom:name", _ATOM_NS)
        thumb_el = entry.find("media:group/media:thumbnail", _ATOM_NS)
        views_el = entry.find("media:group/media:community/media:statistics", _ATOM_NS)

        vid = (vid_el.text or "").strip() if vid_el is not None else ""
        if not vid:
            continue
        title = (title_el.text or "").strip() if title_el is not None else vid
        published = (pub_el.text or "").strip() if pub_el is not None else ""
        author = (author_el.text or "").strip() if author_el is not None else ch_name
        thumb = thumb_el.attrib.get("url", "") if thumb_el is not None else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        views = 0
        if views_el is not None and "views" in views_el.attrib:
            try:
                views = int(views_el.attrib["views"])
            except ValueError:
                pass
        items.append(
            VideoItem(
                video_id=vid,
                title=title,
                channel=author or ch_name,
                channel_id=ch_id,
                channel_url=ch_url,
                duration=0,
                view_count=views,
                thumbnail_url=thumb,
                published=published,
            )
        )
    return items


def fetch_subscription_feed(subscriptions: List[dict], max_per_channel: int = 8) -> List[VideoItem]:
    """Fetch recent uploads concurrently via YouTube Atom XML feeds."""
    if not subscriptions:
        return []
    all_items: List[VideoItem] = []
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(subscriptions)))) as pool:
        futs = [pool.submit(_fetch_channel_atom, sub, max_per_channel) for sub in subscriptions]
        for fut in as_completed(futs):
            try:
                all_items.extend(fut.result())
            except Exception:
                pass
    all_items.sort(key=lambda item: item.published, reverse=True)
    return all_items

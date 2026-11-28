"""Built-in lightweight WebKit content-blocker rules for PineBrowse."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import gi

gi.require_version("WebKit", "6.0")
from gi.repository import Gio, GLib, WebKit  # noqa: E402

FILTER_ID = "pinebrowse-adblock-v1"

BLOCKED_DOMAINS = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "google-analytics.com",
    "googletagmanager.com",
    "googletagservices.com",
    "adservice.google.com",
    "pagead2.googlesyndication.com",
    "adnxs.com",
    "taboola.com",
    "outbrain.com",
    "connect.facebook.net",
    "scorecardresearch.com",
    "criteo.com",
    "criteo.net",
    "amazon-adsystem.com",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
    "casalemedia.com",
    "quantserve.com",
    "adsrvr.org",
    "hotjar.com",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "sentry.io",
    "newrelic.com",
    "nr-data.net",
    "chartbeat.com",
    "moatads.com",
    "ads-twitter.com",
    "advertising.com",
)


def build_rules_json() -> bytes:
    """Build WebKit JSON content-blocker rules blocking third-party ad/tracker domains."""
    rules = [
        {
            "trigger": {
                "url-filter": f"^https?://([^/]+\\.)?{domain.replace('.', '\\.')}/",
                "load-type": ["third-party"],
            },
            "action": {"type": "block"},
        }
        for domain in BLOCKED_DOMAINS
    ]
    return json.dumps(rules).encode("utf-8")


def load_or_compile_filter(
    store_dir: Path,
    callback: Callable[[WebKit.UserContentFilter | None], None],
) -> None:
    """Compile or load the compiled WebKit.UserContentFilter asynchronously."""
    store_dir.mkdir(parents=True, exist_ok=True)
    store = WebKit.UserContentFilterStore.new(str(store_dir))

    def on_saved(st: WebKit.UserContentFilterStore, res: Gio.AsyncResult) -> None:
        try:
            flt = st.save_finish(res)
            callback(flt)
        except Exception:
            callback(None)

    def on_loaded(st: WebKit.UserContentFilterStore, res: Gio.AsyncResult) -> None:
        try:
            flt = st.load_finish(res)
            callback(flt)
        except Exception:
            gbytes = GLib.Bytes.new(build_rules_json())
            st.save(FILTER_ID, gbytes, None, on_saved)

    store.load(FILTER_ID, None, on_loaded)

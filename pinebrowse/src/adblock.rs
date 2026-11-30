//! Built-in native WebKit Content-Blocker rules & static cosmetic hiding for PineBrowse.

use gtk4::gio;
use gtk4::glib;
use std::fs;
use std::path::Path;
use std::rc::Rc;
use webkit6::{UserContentFilter, UserContentFilterStore};

pub const FILTER_ID: &str = "pinebrowse-adblock-v2";

pub const BLOCKED_DOMAINS: &[&str] = &[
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
    "demdex.net",
    "omtrdc.net",
    "branch.io",
    "app.link",
    "appsflyer.com",
    "adjust.com",
    "amplitude.com",
    "fullstory.com",
    "clarity.ms",
    "mouseflow.com",
    "crazyegg.com",
    "optimizely.com",
    "tiktokcdn.com",
    "byteoversea.com",
    "adcolony.com",
    "unityads.unity3d.com",
    "applovin.com",
    "chartboost.com",
    "vungle.com",
    "cookielaw.org",
    "onetrust.com",
    "cookiebot.com",
    "trustarc.com",
    "consensu.org",
];

const COSMETIC_HIDE_SELECTOR: &str = "#onetrust-banner-sdk, #onetrust-consent-sdk, \
    .fc-consent-root, #CybotCookiebotDialog, [id*=\"cookie-banner\"], \
    [class*=\"cookie-banner\"], [class*=\"ad-slot\"], ins.adsbygoogle";

/// Build WebKit JSON content-blocker rules blocking third-party ad/tracker domains
/// plus a zero-JS native CSS display-none rule for common cookie/ad overlays.
pub fn build_rules_json() -> Vec<u8> {
    let mut rules: Vec<serde_json::Value> = BLOCKED_DOMAINS
        .iter()
        .map(|domain| {
            let escaped = domain.replace('.', "\\.");
            serde_json::json!({
                "trigger": {
                    "url-filter": format!("^https?://([^/]+\\.)?{escaped}/"),
                    "load-type": ["third-party"],
                },
                "action": { "type": "block" }
            })
        })
        .collect();

    rules.push(serde_json::json!({
        "trigger": {
            "url-filter": "^https?://"
        },
        "action": {
            "type": "css-display-none",
            "selector": COSMETIC_HIDE_SELECTOR
        }
    }));

    serde_json::to_vec(&rules).unwrap_or_else(|_| b"[]".to_vec())
}

/// Asynchronously load pre-compiled filter bytecode or compile & cache it on disk.
pub fn load_or_compile_filter<F>(store_dir: &Path, callback: F)
where
    F: Fn(Option<UserContentFilter>) + 'static,
{
    let _ = fs::create_dir_all(store_dir);
    let store = UserContentFilterStore::new(&store_dir.to_string_lossy());
    let cb = Rc::new(callback);

    let store_save = store.clone();
    let cb_load = cb.clone();
    store.load(FILTER_ID, gio::Cancellable::NONE, move |res| match res {
        Ok(filter) => cb_load(Some(filter)),
        Err(_) => {
            let bytes = glib::Bytes::from_owned(build_rules_json());
            let cb_done = cb_load.clone();
            store_save.save(FILTER_ID, &bytes, gio::Cancellable::NONE, move |save_res| {
                cb_done(save_res.ok());
            });
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rules_json_is_valid_and_includes_cosmetic_hide() {
        let raw = build_rules_json();
        let parsed: serde_json::Value = serde_json::from_slice(&raw).expect("valid JSON");
        let arr = parsed.as_array().expect("JSON array");
        assert_eq!(arr.len(), BLOCKED_DOMAINS.len() + 1);
        assert_eq!(arr.last().unwrap()["action"]["type"], "css-display-none");
    }
}

//! Context capture (GPS via ModemManager NMEA + GeoClue2, local time/day, Nominatim place,
//! Open-Meteo weather) and public internet profile auto-fill for PineContacts.

use crate::models::{CaptureMetadata, GeoPoint};
use gtk4::glib::prelude::*;
use gtk4::{gio, glib};
use serde_json::Value;
use std::env;
use std::process::{Command, Stdio};
use std::thread;
use std::time::Duration;

fn is_offline_test() -> bool {
    env::var("PINECONTACTS_OFFLINE_TEST").is_ok_and(|v| v == "1")
}

fn url_encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len() * 2);
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else if b == b' ' {
            out.push('+');
        } else {
            out.push_str(&format!("%{:02X}", b));
        }
    }
    out
}

fn curl_get(url: &str, max_time_secs: &str) -> Option<String> {
    if is_offline_test() {
        return None;
    }
    let out = Command::new("/usr/bin/curl")
        .args([
            "-fsSL",
            "--max-time",
            max_time_secs,
            "--connect-timeout",
            "3",
            "-A",
            "PineContacts-PinePhone/0.1 (Mobian)",
            url,
        ])
        .stderr(Stdio::null())
        .output()
        .ok()?;
    if out.status.success() {
        Some(String::from_utf8_lossy(&out.stdout).to_string())
    } else {
        None
    }
}

fn nmea_coord_to_decimal(coord: &str, hemi: &str) -> Option<f64> {
    let s = coord.trim();
    let h = hemi.trim().to_ascii_uppercase();
    if s.is_empty() || !matches!(h.as_str(), "N" | "S" | "E" | "W") {
        return None;
    }
    let dot = s.find('.')?;
    if dot < 3 {
        return None;
    }
    let deg: f64 = s[..dot - 2].parse().ok()?;
    let mins: f64 = s[dot - 2..].parse().ok()?;
    let mut val = deg + (mins / 60.0);
    if h == "S" || h == "W" {
        val = -val;
    }
    if ((h == "N" || h == "S") && val.abs() > 90.0) || ((h == "E" || h == "W") && val.abs() > 180.0)
    {
        return None;
    }
    Some(val)
}

pub fn parse_nmea_coords(text: &str) -> Option<GeoPoint> {
    let mut fix: Option<GeoPoint> = None;
    for raw_line in text.lines() {
        let Some(dollar) = raw_line.find('$') else {
            continue;
        };
        let mut sentence = raw_line[dollar..].trim();
        if let Some(star) = sentence.find('*') {
            sentence = &sentence[..star];
        }
        let parts: Vec<&str> = sentence.split(',').collect();
        if parts.is_empty() || parts[0].len() < 4 {
            continue;
        }
        let talker = parts[0][1..].to_ascii_uppercase();
        let kind = &talker[talker.len().saturating_sub(3)..];
        let parsed = match kind {
            "GGA" if parts.len() >= 7 => {
                if parts[6].trim().parse::<i32>().unwrap_or(0) >= 1 {
                    match (
                        nmea_coord_to_decimal(parts[2], parts[3]),
                        nmea_coord_to_decimal(parts[4], parts[5]),
                    ) {
                        (Some(lat), Some(lon)) => Some(GeoPoint { lat, lon }),
                        _ => None,
                    }
                } else {
                    None
                }
            }
            "GNS" if parts.len() >= 7 => {
                let mode = parts[6].to_ascii_uppercase();
                if mode.chars().any(|c| matches!(c, 'A' | 'D' | 'R' | 'F')) {
                    match (
                        nmea_coord_to_decimal(parts[2], parts[3]),
                        nmea_coord_to_decimal(parts[4], parts[5]),
                    ) {
                        (Some(lat), Some(lon)) => Some(GeoPoint { lat, lon }),
                        _ => None,
                    }
                } else {
                    None
                }
            }
            "RMC" if parts.len() >= 7 => {
                if parts[2].trim().eq_ignore_ascii_case("A") {
                    match (
                        nmea_coord_to_decimal(parts[3], parts[4]),
                        nmea_coord_to_decimal(parts[5], parts[6]),
                    ) {
                        (Some(lat), Some(lon)) => Some(GeoPoint { lat, lon }),
                        _ => None,
                    }
                } else {
                    None
                }
            }
            _ => None,
        };
        if let Some(pt) = parsed {
            if pt.lat.abs() > 0.0001 || pt.lon.abs() > 0.0001 {
                fix = Some(pt);
            }
        }
    }
    fix
}

fn set_geoclue_prop(bus: &gio::DBusConnection, path: &str, prop: &str, val: glib::Variant) {
    let params = ("org.freedesktop.GeoClue2.Client", prop, val).to_variant();
    let _ = bus.call_sync(
        Some("org.freedesktop.GeoClue2"),
        path,
        "org.freedesktop.DBus.Properties",
        "Set",
        Some(&params),
        None,
        gio::DBusCallFlags::NONE,
        2000,
        gio::Cancellable::NONE,
    );
}

fn poll_geoclue_gps() -> Option<GeoPoint> {
    let bus = gio::bus_get_sync(gio::BusType::System, gio::Cancellable::NONE).ok()?;
    let mgr_rep = bus
        .call_sync(
            Some("org.freedesktop.GeoClue2"),
            "/org/freedesktop/GeoClue2/Manager",
            "org.freedesktop.GeoClue2.Manager",
            "GetClient",
            None,
            glib::VariantTy::new("(o)").ok(),
            gio::DBusCallFlags::NONE,
            2500,
            gio::Cancellable::NONE,
        )
        .ok()?;
    let client_path = mgr_rep.child_value(0).str()?.to_string();

    set_geoclue_prop(&bus, &client_path, "DesktopId", "org.pinephone.PineContacts".to_variant());
    set_geoclue_prop(&bus, &client_path, "RequestedAccuracyLevel", 8u32.to_variant());
    set_geoclue_prop(&bus, &client_path, "DistanceThreshold", 0u32.to_variant());
    set_geoclue_prop(&bus, &client_path, "TimeThreshold", 1u32.to_variant());

    let started = bus
        .call_sync(
            Some("org.freedesktop.GeoClue2"),
            &client_path,
            "org.freedesktop.GeoClue2.Client",
            "Start",
            None,
            None,
            gio::DBusCallFlags::NONE,
            2500,
            gio::Cancellable::NONE,
        )
        .is_ok();

    let mut out_pt = None;
    if started {
        let prop_args = ("org.freedesktop.GeoClue2.Client", "Location").to_variant();
        for attempt in 0..8 {
            if let Ok(rep) = bus.call_sync(
                Some("org.freedesktop.GeoClue2"),
                &client_path,
                "org.freedesktop.DBus.Properties",
                "Get",
                Some(&prop_args),
                glib::VariantTy::new("(v)").ok(),
                gio::DBusCallFlags::NONE,
                1500,
                gio::Cancellable::NONE,
            ) {
                if let Some(loc_path) = rep
                    .child_value(0)
                    .get::<glib::Variant>()
                    .and_then(|v| v.str().map(|s| s.to_string()))
                {
                    if !loc_path.is_empty() && loc_path != "/" {
                        if let Ok(loc_rep) = bus.call_sync(
                            Some("org.freedesktop.GeoClue2"),
                            &loc_path,
                            "org.freedesktop.DBus.Properties",
                            "GetAll",
                            Some(&("org.freedesktop.GeoClue2.Location",).to_variant()),
                            glib::VariantTy::new("(a{sv})").ok(),
                            gio::DBusCallFlags::NONE,
                            1500,
                            gio::Cancellable::NONE,
                        ) {
                            let dict = glib::VariantDict::new(Some(&loc_rep.child_value(0)));
                            let lat = dict.lookup::<f64>("Latitude").ok().flatten();
                            let lon = dict.lookup::<f64>("Longitude").ok().flatten();
                            let acc = dict.lookup::<f64>("Accuracy").ok().flatten().unwrap_or(9999.0);
                            let desc = dict
                                .lookup::<String>("Description")
                                .ok()
                                .flatten()
                                .unwrap_or_default()
                                .to_ascii_lowercase();
                            let is_geoip = desc.contains("geoip")
                                || desc.contains("ipf")
                                || desc.contains("fallback");
                            if !is_geoip && acc.is_finite() && acc <= 500.0 {
                                if let (Some(la), Some(lo)) = (lat, lon) {
                                    if la.is_finite()
                                        && lo.is_finite()
                                        && (la.abs() > 0.0001 || lo.abs() > 0.0001)
                                    {
                                        out_pt = Some(GeoPoint { lat: la, lon: lo });
                                        break;
                                    }
                                }
                            }
                        }
                    }
                }
            }
            if attempt < 7 {
                thread::sleep(Duration::from_millis(200));
            }
        }
        let _ = bus.call_sync(
            Some("org.freedesktop.GeoClue2"),
            &client_path,
            "org.freedesktop.GeoClue2.Client",
            "Stop",
            None,
            None,
            gio::DBusCallFlags::NONE,
            1500,
            gio::Cancellable::NONE,
        );
    }
    out_pt
}

/// Query ModemManager (`mmcli` NMEA/raw) and GeoClue2 for live GPS coordinates.
pub fn poll_current_gps() -> Option<GeoPoint> {
    if is_offline_test() {
        return None;
    }
    if let Ok(out) = Command::new("/usr/bin/mmcli")
        .args(["-m", "any", "--location-get"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    {
        if out.status.success() {
            let text = String::from_utf8_lossy(&out.stdout);
            if let Some(pt) = parse_nmea_coords(&text) {
                return Some(pt);
            }
        }
    }
    poll_geoclue_gps()
}

pub fn current_time_fields() -> (String, String, String, String, String) {
    let raw = Command::new("/bin/date")
        .arg("+%Y-%m-%dT%H:%M:%S%z|%Y-%m-%d|%H:%M|%A|%H")
        .output()
        .ok()
        .and_then(|o| {
            if o.status.success() {
                Some(String::from_utf8_lossy(&o.stdout).trim().to_string())
            } else {
                None
            }
        })
        .unwrap_or_else(|| "2026-12-05T12:00:00Z|2026-12-05|12:00|Saturday|12".to_string());
    let parts: Vec<&str> = raw.split('|').collect();
    let iso = parts.first().copied().unwrap_or("2026-12-05T12:00:00Z").to_string();
    let date = parts.get(1).copied().unwrap_or("2026-12-05").to_string();
    let hm = parts.get(2).copied().unwrap_or("12:00").to_string();
    let dow = parts.get(3).copied().unwrap_or("Saturday").to_string();
    let hour: u32 = parts.get(4).and_then(|s| s.parse().ok()).unwrap_or(12);
    let tod = match hour {
        5..=11 => "morning",
        12..=16 => "afternoon",
        17..=20 => "evening",
        _ => "night",
    }
    .to_string();
    (iso, date, hm, dow, tod)
}

pub fn reverse_geocode_place(pt: GeoPoint) -> Option<String> {
    let url = format!(
        "https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={:.6}&lon={:.6}&zoom=18&addressdetails=1",
        pt.lat, pt.lon
    );
    let body = curl_get(&url, "5")?;
    let v: Value = serde_json::from_str(&body).ok()?;
    let mut parts: Vec<String> = Vec::new();
    if let Some(name) = v.get("name").and_then(|x| x.as_str()).map(str::trim) {
        if !name.is_empty() {
            parts.push(name.to_string());
        }
    }
    if let Some(addr) = v.get("address").and_then(|x| x.as_object()) {
        for key in ["tourism", "amenity", "hotel", "building", "road", "suburb", "city", "town", "village"] {
            if let Some(s) = addr.get(key).and_then(|x| x.as_str()).map(str::trim) {
                if !s.is_empty() && !parts.iter().any(|p| p.eq_ignore_ascii_case(s)) && parts.len() < 4 {
                    parts.push(s.to_string());
                }
            }
        }
    }
    if !parts.is_empty() {
        Some(parts.join(", "))
    } else {
        v.get("display_name")
            .and_then(|x| x.as_str())
            .map(|s| s.split(',').take(3).collect::<Vec<_>>().join(",").trim().to_string())
    }
}

fn wmo_weather_label(code: i64) -> &'static str {
    match code {
        0 => "Clear / Sunny",
        1 | 2 => "Partly Cloudy",
        3 => "Overcast / Cloudy",
        45 | 48 => "Foggy",
        51..=57 => "Drizzle / Rainy",
        61..=67 | 80..=82 => "Rainy",
        71..=77 | 85 | 86 => "Snowy",
        95 | 96 | 99 => "Stormy (Thunderstorm)",
        _ => "Mixed Skies",
    }
}

pub fn fetch_current_weather(pt: GeoPoint) -> Option<String> {
    let url = format!(
        "https://api.open-meteo.com/v1/forecast?latitude={:.5}&longitude={:.5}&current=temperature_2m,weather_code,wind_speed_10m",
        pt.lat, pt.lon
    );
    let body = curl_get(&url, "5")?;
    let v: Value = serde_json::from_str(&body).ok()?;
    let cur = v.get("current")?;
    let temp = cur.get("temperature_2m").and_then(|x| x.as_f64());
    let code = cur.get("weather_code").and_then(|x| x.as_i64()).unwrap_or(0);
    let wind = cur.get("wind_speed_10m").and_then(|x| x.as_f64());
    let label = wmo_weather_label(code);
    match (temp, wind) {
        (Some(t), Some(w)) => Some(format!("{label}, {:.0}°C (wind {:.0} km/h)", t, w)),
        (Some(t), None) => Some(format!("{label}, {:.0}°C", t)),
        _ => Some(label.to_string()),
    }
}

/// Capture full AI-searchable context metadata (`when`, `GPS`, `place`, `weather`, `time_of_day`).
pub fn capture_full_metadata() -> CaptureMetadata {
    let (created_at_iso, created_date, created_time_local, day_of_week, time_of_day) =
        current_time_fields();
    let gps = poll_current_gps();
    let (location_place, weather_summary) = if let Some(pt) = gps {
        (
            reverse_geocode_place(pt).unwrap_or_default(),
            fetch_current_weather(pt).unwrap_or_default(),
        )
    } else {
        (String::new(), String::new())
    };
    let meeting_context = match (location_place.is_empty(), weather_summary.is_empty()) {
        (false, false) => format!("Met at {location_place} on {day_of_week} {time_of_day} ({weather_summary})"),
        (false, true) => format!("Met at {location_place} on {day_of_week} {time_of_day}"),
        (true, false) => format!("Added on {day_of_week} {time_of_day} ({weather_summary})"),
        (true, true) => format!("Added on {created_date} {created_time_local} ({day_of_week} {time_of_day})"),
    };
    CaptureMetadata {
        created_at_iso,
        created_date,
        created_time_local,
        time_of_day,
        day_of_week,
        gps,
        location_place,
        weather_summary,
        meeting_context,
    }
}

#[derive(Debug, Clone, Default)]
pub struct PublicProfileFill {
    pub company: String,
    pub job_title: String,
    pub website: String,
    pub linkedin: String,
    pub instagram: String,
    pub notes_summary: String,
    pub source_note: String,
}

fn strip_html_tags(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut in_tag = false;
    for ch in s.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => in_tag = false,
            _ if !in_tag => out.push(ch),
            _ => {}
        }
    }
    out.replace("&amp;", "&")
        .replace("&quot;", "\"")
        .replace("&#x27;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

/// Extract public social handles/websites from search result HTML/text snippets.
pub fn extract_public_links(text: &str, fill: &mut PublicProfileFill) {
    let lower = text.to_ascii_lowercase();
    if fill.linkedin.is_empty() {
        if let Some(pos) = lower.find("linkedin.com/in/") {
            let tail = &text[pos + "linkedin.com/in/".len()..];
            let handle: String = tail
                .chars()
                .take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
                .collect();
            if handle.len() >= 2 {
                fill.linkedin = format!("https://linkedin.com/in/{handle}");
            }
        }
    }
    if fill.instagram.is_empty() {
        if let Some(pos) = lower.find("instagram.com/") {
            let tail = &text[pos + "instagram.com/".len()..];
            let handle: String = tail
                .chars()
                .take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.'))
                .collect();
            if handle.len() >= 2 && !matches!(handle.as_str(), "p" | "reel" | "explore") {
                fill.instagram = format!("@{handle}");
            }
        }
    }
}

/// Search public sources (Wikipedia + DuckDuckGo Instant Answer / HTML lite) to auto-fill blank profile fields.
pub fn autofill_public_profile(full_name: &str, company_hint: &str) -> Result<PublicProfileFill, String> {
    if is_offline_test() {
        return Err("Offline test mode active".to_string());
    }
    let name = full_name.trim();
    if name.len() < 2 {
        return Err("Enter a person's name first".to_string());
    }
    let query = if company_hint.trim().is_empty() {
        name.to_string()
    } else {
        format!("{name} {}", company_hint.trim())
    };
    let mut fill = PublicProfileFill::default();
    let mut sources = Vec::new();

    // 1. Wikipedia REST summary (exact/title match)
    let wiki_title = url_encode(&name.replace(' ', "_"));
    let wiki_url = format!("https://en.wikipedia.org/api/rest_v1/page/summary/{wiki_title}");
    if let Some(raw) = curl_get(&wiki_url, "5") {
        if let Ok(v) = serde_json::from_str::<Value>(&raw) {
            let page_type = v.get("type").and_then(|x| x.as_str()).unwrap_or("");
            if page_type == "standard" {
                if let Some(desc) = v.get("description").and_then(|x| x.as_str()) {
                    fill.job_title = desc.to_string();
                }
                if let Some(ext) = v.get("extract").and_then(|x| x.as_str()) {
                    let clip: String = ext.chars().take(360).collect();
                    fill.notes_summary = clip;
                }
                if let Some(url) = v
                    .pointer("/content_urls/desktop/page")
                    .and_then(|x| x.as_str())
                {
                    fill.website = url.to_string();
                }
                sources.push("Wikipedia");
            }
        }
    }

    // 2. DuckDuckGo Instant Answer API
    let ddg_url = format!(
        "https://api.duckduckgo.com/?q={}&format=json&no_html=1&skip_disambig=1",
        url_encode(&query)
    );
    if let Some(raw) = curl_get(&ddg_url, "5") {
        if let Ok(v) = serde_json::from_str::<Value>(&raw) {
            if fill.notes_summary.is_empty() {
                if let Some(abs) = v.get("AbstractText").and_then(|x| x.as_str()).map(str::trim) {
                    if !abs.is_empty() {
                        fill.notes_summary = abs.chars().take(360).collect();
                        sources.push("DuckDuckGo");
                    }
                }
            }
            if fill.website.is_empty() {
                if let Some(u) = v.get("AbstractURL").and_then(|x| x.as_str()).map(str::trim) {
                    if !u.is_empty() {
                        fill.website = u.to_string();
                    }
                }
            }
            extract_public_links(&raw, &mut fill);
        }
    }

    // 3. DuckDuckGo HTML lite for public LinkedIn / Instagram / company snippets
    let ddg_html_url = format!("https://html.duckduckgo.com/html/?q={}", url_encode(&query));
    if let Some(html) = curl_get(&ddg_html_url, "6") {
        extract_public_links(&html, &mut fill);
        if fill.notes_summary.is_empty() {
            let cleaned = strip_html_tags(&html);
            if let Some(idx) = cleaned.to_ascii_lowercase().find(&name.to_ascii_lowercase()) {
                let slice: String = cleaned[idx..].chars().take(260).collect();
                if slice.len() > 25 {
                    fill.notes_summary = slice;
                    sources.push("Web Snippets");
                }
            }
        }
    }

    fill.source_note = if sources.is_empty() {
        "Public web search".to_string()
    } else {
        sources.join(" + ")
    };

    if fill.notes_summary.is_empty()
        && fill.website.is_empty()
        && fill.linkedin.is_empty()
        && fill.instagram.is_empty()
    {
        return Err(format!("No public web info found for \"{name}\""));
    }
    Ok(fill)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn public_link_extraction_and_nmea_parsing_work() {
        let mut fill = PublicProfileFill::default();
        let html = "Profile: https://www.linkedin.com/in/janesmith-eng and Instagram https://instagram.com/jane.smith_art";
        extract_public_links(html, &mut fill);
        assert_eq!(fill.linkedin, "https://linkedin.com/in/janesmith-eng");
        assert_eq!(fill.instagram, "@jane.smith_art");

        let rmc = "$GPRMC,014000.00,A,5135.5316,N,00125.6061,W,0.0,0.0,041226,,,A*7F";
        let pt = parse_nmea_coords(rmc).expect("parse nmea");
        assert!((pt.lat - 51.59219).abs() < 0.001);
    }
}

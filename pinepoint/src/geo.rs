//! Geospatial math, Slippy Map tile coordinates, offline regional taxonomy, and ModemManager GPS query.

use gtk4::glib::prelude::*;
use gtk4::{gio, glib};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone, Default)]
pub struct GpsSnapshot {
    pub point: Option<GeoPoint>,
    pub accuracy_m: Option<f64>,
    pub source: String,
    pub sats_tracking: usize,
    pub sats_in_view: usize,
    pub fallback_desc: Option<String>,
}

const EARTH_RADIUS_M: f64 = 6_371_000.0;

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct GeoPoint {
    pub lat: f64,
    pub lon: f64,
}

impl Default for GeoPoint {
    fn default() -> Self {
        // Fallback default coordinate until live GPS fix arrives
        Self {
            lat: 51.5074,
            lon: -0.1278,
        }
    }
}

/// Great-circle distance in meters between two WGS84 coordinates.
pub fn haversine_meters(a: GeoPoint, b: GeoPoint) -> f64 {
    let lat1 = a.lat.to_radians();
    let lat2 = b.lat.to_radians();
    let dlat = (b.lat - a.lat).to_radians();
    let dlon = (b.lon - a.lon).to_radians();

    let s1 = (dlat / 2.0).sin();
    let s2 = (dlon / 2.0).sin();
    let h = s1 * s1 + lat1.cos() * lat2.cos() * s2 * s2;
    2.0 * EARTH_RADIUS_M * h.clamp(0.0, 1.0).sqrt().asin()
}

/// Local tangent-plane offset `(dx_east_m, dy_north_m)` from `origin` to `pt`.
pub fn local_offset_meters(origin: GeoPoint, pt: GeoPoint) -> (f64, f64) {
    let mean_lat = ((origin.lat + pt.lat) * 0.5).to_radians();
    let dlat = (pt.lat - origin.lat).to_radians();
    let dlon = (pt.lon - origin.lon).to_radians();
    let dy_north = dlat * EARTH_RADIUS_M;
    let dx_east = dlon * EARTH_RADIUS_M * mean_lat.cos().max(0.01);
    (dx_east, dy_north)
}

/// Shift `origin` by `(dx_east_m, dy_north_m)` meters.
pub fn offset_point(origin: GeoPoint, dx_east_m: f64, dy_north_m: f64) -> GeoPoint {
    let dlat = (dy_north_m / EARTH_RADIUS_M).to_degrees();
    let cos_lat = origin.lat.to_radians().cos().abs().max(0.01);
    let dlon = (dx_east_m / (EARTH_RADIUS_M * cos_lat)).to_degrees();
    GeoPoint {
        lat: (origin.lat + dlat).clamp(-85.0, 85.0),
        lon: (((origin.lon + dlon) + 180.0).rem_euclid(360.0)) - 180.0,
    }
}

/// Convert WGS84 coordinate to OSM Slippy Map `(tile_x, tile_y, pixel_x_in_tile, pixel_y_in_tile)` at `zoom`.
pub fn lat_lon_to_osm_tile(lat: f64, lon: f64, zoom: u32) -> (u32, u32, f64, f64) {
    let n = (1u64 << zoom) as f64;
    let lat_clamped = lat.clamp(-85.05112878, 85.05112878).to_radians();
    let xf = ((lon + 180.0) / 360.0) * n;
    let yf = (1.0 - (lat_clamped.tan() + 1.0 / lat_clamped.cos()).ln() / std::f64::consts::PI)
        * 0.5
        * n;

    let max_idx = (1u32 << zoom).saturating_sub(1);
    let tx = (xf.floor() as i64).clamp(0, i64::from(max_idx)) as u32;
    let ty = (yf.floor() as i64).clamp(0, i64::from(max_idx)) as u32;
    let px = (xf - f64::from(tx)) * 256.0;
    let py = (yf - f64::from(ty)) * 256.0;
    (tx, ty, px, py)
}

#[derive(Debug, Clone, Copy)]
pub struct RegionInfo {
    pub country: &'static str,
    pub resource_name: &'static str,
    pub operative_archetype: &'static str,
    pub bonus_aim: i32,
    pub bonus_mobility: i32,
}

/// Offline coarse bounding-box country/region lookup granting travel-specific resources & recruits.
pub fn detect_region(pt: GeoPoint) -> RegionInfo {
    let lat = pt.lat;
    let lon = pt.lon;
    if (49.8..=60.9).contains(&lat) && (-8.6..=1.8).contains(&lon) {
        RegionInfo {
            country: "United Kingdom",
            resource_name: "Isle Signal Mesh",
            operative_archetype: "Thames Shadow",
            bonus_aim: 6,
            bonus_mobility: 1,
        }
    } else if (51.3..=55.5).contains(&lat) && (-10.6..=-5.3).contains(&lon) {
        RegionInfo {
            country: "Ireland",
            resource_name: "Celtic Repeater Core",
            operative_archetype: "Gael Scout",
            bonus_aim: 4,
            bonus_mobility: 2,
        }
    } else if (41.3..=51.1).contains(&lat) && (-5.2..=9.6).contains(&lon) {
        RegionInfo {
            country: "France",
            resource_name: "HexGrid Fiber",
            operative_archetype: "Maquis Saboteur",
            bonus_aim: 5,
            bonus_mobility: 2,
        }
    } else if (47.2..=55.1).contains(&lat) && (5.8..=15.1).contains(&lon) {
        RegionInfo {
            country: "Germany",
            resource_name: "Alpine Precision Optics",
            operative_archetype: "Rhine Marksman",
            bonus_aim: 8,
            bonus_mobility: 0,
        }
    } else if (36.0..=43.8).contains(&lat) && (-9.4..=3.4).contains(&lon) {
        RegionInfo {
            country: "Spain",
            resource_name: "Iberian Solar Cells",
            operative_archetype: "Sierra Ranger",
            bonus_aim: 5,
            bonus_mobility: 2,
        }
    } else if (36.6..=47.1).contains(&lat) && (6.6..=18.6).contains(&lon) {
        RegionInfo {
            country: "Italy",
            resource_name: "Appian Decryptors",
            operative_archetype: "Venetian Recon",
            bonus_aim: 6,
            bonus_mobility: 1,
        }
    } else if (49.0..=54.9).contains(&lat) && (14.1..=24.2).contains(&lon) {
        RegionInfo {
            country: "Poland",
            resource_name: "Vistula Armor Plates",
            operative_archetype: "Husaria Breacher",
            bonus_aim: 5,
            bonus_mobility: 1,
        }
    } else if (55.0..=71.2).contains(&lat) && (4.5..=31.5).contains(&lon) {
        RegionInfo {
            country: "Nordic Sector",
            resource_name: "Boreal Cryo-Cells",
            operative_archetype: "Frost Stalker",
            bonus_aim: 7,
            bonus_mobility: 1,
        }
    } else if (24.5..=49.5).contains(&lat) && (-125.0..=-66.5).contains(&lon) {
        RegionInfo {
            country: "United States",
            resource_name: "Silicon Micro-Cores",
            operative_archetype: "Minuteman SpecOps",
            bonus_aim: 7,
            bonus_mobility: 1,
        }
    } else if (42.0..=83.0).contains(&lat) && (-141.0..=-52.5).contains(&lon) {
        RegionInfo {
            country: "Canada",
            resource_name: "Tundra Transceivers",
            operative_archetype: "Boreal Pathfinder",
            bonus_aim: 5,
            bonus_mobility: 2,
        }
    } else if (30.5..=45.6).contains(&lat) && (129.0..=146.0).contains(&lon) {
        RegionInfo {
            country: "Japan",
            resource_name: "Kyoto Cyber-Lenses",
            operative_archetype: "Shinkansen Ghost",
            bonus_aim: 8,
            bonus_mobility: 2,
        }
    } else if (-43.7..=-10.5).contains(&lat) && (113.0..=154.0).contains(&lon) {
        RegionInfo {
            country: "Australia",
            resource_name: "Outback Relay Batteries",
            operative_archetype: "Southern Lancer",
            bonus_aim: 6,
            bonus_mobility: 2,
        }
    } else if (-33.8..=5.3).contains(&lat) && (-74.0..=-34.5).contains(&lon) {
        RegionInfo {
            country: "Brazil",
            resource_name: "Amazon Bio-Sensors",
            operative_archetype: "Canopy Viper",
            bonus_aim: 5,
            bonus_mobility: 2,
        }
    } else {
        RegionInfo {
            country: "International Sector",
            resource_name: "Alloy Scrap Cache",
            operative_archetype: "Frontier Partisan",
            bonus_aim: 4,
            bonus_mobility: 1,
        }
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
    if (h == "N" || h == "S") && val.abs() > 90.0 {
        return None;
    }
    if (h == "E" || h == "W") && val.abs() > 180.0 {
        return None;
    }
    Some(val)
}

/// Parse NMEA 0183 sentences into a `GpsSnapshot` with decimal coords, accuracy & satellite counts.
pub fn parse_nmea_snapshot(text: &str) -> GpsSnapshot {
    let mut fix: Option<GeoPoint> = None;
    let mut hdop: Option<f64> = None;
    let mut gsv_in_view: HashSet<(String, String)> = HashSet::new();
    let mut gsv_tracking: HashSet<(String, String)> = HashSet::new();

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
        let talker_msg = parts[0][1..].to_ascii_uppercase();
        let msg_type = &talker_msg[talker_msg.len().saturating_sub(3)..];
        let parsed = match msg_type {
            "GGA" if parts.len() >= 7 => {
                if let Some(h) = parts.get(8).and_then(|s| s.trim().parse::<f64>().ok()) {
                    if h.is_finite() && h > 0.0 {
                        hdop = Some(h);
                    }
                }
                let q: i32 = parts[6].trim().parse().unwrap_or(0);
                if q >= 1 {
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
                if let Some(h) = parts.get(8).and_then(|s| s.trim().parse::<f64>().ok()) {
                    if h.is_finite() && h > 0.0 {
                        hdop = Some(h);
                    }
                }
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
            "GSV" if parts.len() >= 4 => {
                let talker = talker_msg.get(..2).unwrap_or("GN").to_string();
                let mut i = 4usize;
                while i + 3 < parts.len() {
                    let prn = parts[i].trim();
                    if !prn.is_empty() {
                        let key = (talker.clone(), prn.to_string());
                        gsv_in_view.insert(key.clone());
                        if let Some(snr_s) = parts.get(i + 3) {
                            if snr_s.trim().parse::<f64>().is_ok_and(|v| v > 0.0) {
                                gsv_tracking.insert(key);
                            }
                        }
                    }
                    i += 4;
                }
                None
            }
            _ => None,
        };
        if let Some(pt) = parsed {
            if pt.lat.abs() > 0.0001 || pt.lon.abs() > 0.0001 {
                fix = Some(pt);
            }
        }
    }

    let accuracy_m = fix.map(|_| {
        hdop.filter(|h| h.is_finite() && *h > 0.0)
            .map(|h| (h * 5.0).max(3.0))
            .unwrap_or(15.0)
    });
    GpsSnapshot {
        point: fix,
        accuracy_m,
        source: if fix.is_some() {
            "EG25-G GNSS".to_string()
        } else {
            String::new()
        },
        sats_tracking: gsv_tracking.len(),
        sats_in_view: gsv_in_view.len(),
        fallback_desc: None,
    }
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

fn start_geoclue_client() -> Option<(gio::DBusConnection, String)> {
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
            3000,
            gio::Cancellable::NONE,
        )
        .ok()?;
    let client_path = mgr_rep.child_value(0).str()?.to_string();

    set_geoclue_prop(
        &bus,
        &client_path,
        "DesktopId",
        "org.pinephone.PinePoint".to_variant(),
    );
    set_geoclue_prop(
        &bus,
        &client_path,
        "RequestedAccuracyLevel",
        8u32.to_variant(),
    );
    set_geoclue_prop(&bus, &client_path, "DistanceThreshold", 0u32.to_variant());
    set_geoclue_prop(&bus, &client_path, "TimeThreshold", 1u32.to_variant());

    bus.call_sync(
        Some("org.freedesktop.GeoClue2"),
        &client_path,
        "org.freedesktop.GeoClue2.Client",
        "Start",
        None,
        None,
        gio::DBusCallFlags::NONE,
        3000,
        gio::Cancellable::NONE,
    )
    .ok()?;
    Some((bus, client_path))
}

fn stop_geoclue_client(bus: &gio::DBusConnection, client_path: &str) {
    let _ = bus.call_sync(
        Some("org.freedesktop.GeoClue2"),
        client_path,
        "org.freedesktop.GeoClue2.Client",
        "Stop",
        None,
        None,
        gio::DBusCallFlags::NONE,
        2000,
        gio::Cancellable::NONE,
    );
}

/// Read the latest GeoClue2 Location object; returns `(valid_gnss_fix, coarse_fallback_desc)`.
fn read_geoclue_location(
    bus: &gio::DBusConnection,
    client_path: &str,
) -> (Option<(GeoPoint, f64, String)>, Option<String>) {
    let prop_args = ("org.freedesktop.GeoClue2.Client", "Location").to_variant();
    let Ok(rep) = bus.call_sync(
        Some("org.freedesktop.GeoClue2"),
        client_path,
        "org.freedesktop.DBus.Properties",
        "Get",
        Some(&prop_args),
        glib::VariantTy::new("(v)").ok(),
        gio::DBusCallFlags::NONE,
        2000,
        gio::Cancellable::NONE,
    ) else {
        return (None, None);
    };
    let Some(loc_path) = rep
        .child_value(0)
        .get::<glib::Variant>()
        .and_then(|v| v.str().map(|s| s.to_string()))
    else {
        return (None, None);
    };
    if loc_path.is_empty() || loc_path == "/" {
        return (None, None);
    }
    let Ok(loc_rep) = bus.call_sync(
        Some("org.freedesktop.GeoClue2"),
        &loc_path,
        "org.freedesktop.DBus.Properties",
        "GetAll",
        Some(&("org.freedesktop.GeoClue2.Location",).to_variant()),
        glib::VariantTy::new("(a{sv})").ok(),
        gio::DBusCallFlags::NONE,
        2000,
        gio::Cancellable::NONE,
    ) else {
        return (None, None);
    };

    let dict = glib::VariantDict::new(Some(&loc_rep.child_value(0)));
    let lat = dict.lookup::<f64>("Latitude").ok().flatten();
    let lon = dict.lookup::<f64>("Longitude").ok().flatten();
    let acc = dict.lookup::<f64>("Accuracy").ok().flatten().unwrap_or(9999.0);
    let desc = dict
        .lookup::<String>("Description")
        .ok()
        .flatten()
        .unwrap_or_default();
    let desc_low = desc.to_ascii_lowercase();
    let is_geoip = desc_low.contains("geoip")
        || desc_low.contains("ipf")
        || desc_low.contains("fallback");

    if !is_geoip && acc.is_finite() && acc <= 500.0 {
        if let (Some(la), Some(lo)) = (lat, lon) {
            if la.is_finite() && lo.is_finite() && (la.abs() > 0.0001 || lo.abs() > 0.0001) {
                let src = if desc.trim().is_empty() {
                    "GeoClue2 GNSS".to_string()
                } else {
                    desc
                };
                return (Some((GeoPoint { lat: la, lon: lo }, acc, src)), None);
            }
        }
    }
    let fb = if let (Some(la), Some(lo)) = (lat, lon) {
        Some(format!("{desc} ({la:.4},{lo:.4} ±{acc:.0}m)"))
    } else if !desc.is_empty() {
        Some(desc)
    } else {
        None
    };
    (None, fb)
}

fn poll_mmcli_snapshot() -> GpsSnapshot {
    let mut snap = GpsSnapshot::default();
    let Ok(out) = Command::new("/usr/bin/mmcli")
        .args(["-m", "any", "--location-get"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    else {
        return snap;
    };
    if !out.status.success() {
        return snap;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    snap = parse_nmea_snapshot(&text);
    if snap.point.is_some() {
        return snap;
    }
    let mut lat_opt: Option<f64> = None;
    let mut lon_opt: Option<f64> = None;
    for line in text.lines() {
        let low = line.to_ascii_lowercase();
        if low.contains("latitude:") {
            if let Some(v) = line.split(':').nth(1).and_then(|s| s.trim().parse::<f64>().ok()) {
                if (-90.0..=90.0).contains(&v) {
                    lat_opt = Some(v);
                }
            }
        } else if low.contains("longitude:") {
            if let Some(v) = line.split(':').nth(1).and_then(|s| s.trim().parse::<f64>().ok()) {
                if (-180.0..=180.0).contains(&v) {
                    lon_opt = Some(v);
                }
            }
        }
    }
    if let (Some(lat), Some(lon)) = (lat_opt, lon_opt) {
        if lat.abs() > 0.0001 || lon.abs() > 0.0001 {
            snap.point = Some(GeoPoint { lat, lon });
            snap.accuracy_m = Some(15.0);
            snap.source = "ModemManager Raw".to_string();
        }
    }
    snap
}

/// Perform a one-shot combined ModemManager + GeoClue2 probe (used by CLI diagnostic `--gps-probe`).
pub fn poll_gps_snapshot() -> GpsSnapshot {
    if std::env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return GpsSnapshot::default();
    }
    let mut snap = poll_mmcli_snapshot();
    if snap.point.is_some() {
        return snap;
    }
    if let Some((bus, client_path)) = start_geoclue_client() {
        for attempt in 0..8 {
            let (valid, fb) = read_geoclue_location(&bus, &client_path);
            if fb.is_some() {
                snap.fallback_desc = fb;
            }
            if let Some((pt, acc, src)) = valid {
                snap.point = Some(pt);
                snap.accuracy_m = Some(acc);
                snap.source = src;
                break;
            }
            if attempt < 7 {
                thread::sleep(Duration::from_millis(250));
            }
        }
        stop_geoclue_client(&bus, &client_path);
    }
    // Re-read mmcli once GeoClue woke gps-nmea so satellite counts populate
    let mm_after = poll_mmcli_snapshot();
    if snap.point.is_none() && mm_after.point.is_some() {
        snap.point = mm_after.point;
        snap.accuracy_m = mm_after.accuracy_m;
        snap.source = mm_after.source;
    }
    snap.sats_tracking = snap.sats_tracking.max(mm_after.sats_tracking);
    snap.sats_in_view = snap.sats_in_view.max(mm_after.sats_in_view);
    snap
}

/// Keep a persistent GeoClue2 client active in the background so `gps-nmea` stays enabled and updates live.
pub fn start_gps_watcher(shared: Arc<Mutex<GpsSnapshot>>, stop: Arc<AtomicBool>) {
    if std::env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return;
    }
    thread::spawn(move || {
        let mut geoclue = start_geoclue_client();
        while !stop.load(Ordering::Relaxed) {
            let mut snap = poll_mmcli_snapshot();
            if let Some((ref bus, ref client_path)) = geoclue {
                let (valid, fb) = read_geoclue_location(bus, client_path);
                if snap.point.is_none() {
                    if let Some((pt, acc, src)) = valid {
                        snap.point = Some(pt);
                        snap.accuracy_m = Some(acc);
                        snap.source = src;
                    }
                }
                if fb.is_some() {
                    snap.fallback_desc = fb;
                }
            } else {
                geoclue = start_geoclue_client();
            }
            if let Ok(mut g) = shared.lock() {
                *g = snap;
            }
            for _ in 0..10 {
                if stop.load(Ordering::Relaxed) {
                    break;
                }
                thread::sleep(Duration::from_millis(200));
            }
        }
        if let Some((bus, client_path)) = geoclue {
            stop_geoclue_client(&bus, &client_path);
        }
    });
}

/// 8-wind compass bearing from `from` toward `to`.
pub fn bearing_cardinal(from: GeoPoint, to: GeoPoint) -> &'static str {
    let (dx, dy) = local_offset_meters(from, to);
    if dx.abs() < 0.1 && dy.abs() < 0.1 {
        return "HERE";
    }
    let deg = dx.atan2(dy).to_degrees().rem_euclid(360.0);
    let idx = (((deg + 22.5) / 45.0).floor() as usize) % 8;
    const DIRS: [&str; 8] = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
    DIRS[idx]
}

/// Format distance in meters (`< 1 km`) or kilometers (`>= 1 km`).
pub fn format_distance(meters: f64) -> String {
    if meters < 1000.0 {
        format!("{:.0} m", meters.max(0.0))
    } else {
        format!("{:.1} km", meters / 1000.0)
    }
}

/// Format a remaining duration in seconds cleanly for mobile labels.
pub fn format_countdown(remaining_secs: u64) -> String {
    if remaining_secs == 0 {
        "Expired".to_string()
    } else if remaining_secs >= 86_400 {
        let d = remaining_secs / 86_400;
        let h = (remaining_secs % 86_400) / 3600;
        format!("{d}d {h}h")
    } else if remaining_secs >= 3600 {
        let h = remaining_secs / 3600;
        let m = (remaining_secs % 3600) / 60;
        format!("{h}h {m}m")
    } else {
        let m = (remaining_secs / 60).max(1);
        format!("{m}m")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn haversine_and_local_offset_are_consistent() {
        let a = GeoPoint {
            lat: 51.5074,
            lon: -0.1278,
        };
        let b = offset_point(a, 100.0, 0.0);
        let d = haversine_meters(a, b);
        assert!((d - 100.0).abs() < 1.0, "Expected ~100m, got {d}");

        let (dx, dy) = local_offset_meters(a, b);
        assert!((dx - 100.0).abs() < 1.0 && dy.abs() < 1.0);
    }

    #[test]
    fn region_detection_distinguishes_countries() {
        assert_eq!(detect_region(GeoPoint { lat: 51.5, lon: -0.1 }).country, "United Kingdom");
        assert_eq!(detect_region(GeoPoint { lat: 35.68, lon: 139.76 }).country, "Japan");
        assert_eq!(detect_region(GeoPoint { lat: 40.71, lon: -74.0 }).country, "United States");
    }

    #[test]
    fn nmea_sentences_parse_to_decimal_degrees() {
        let void_nmea = "  GPS  |  nmea: $GPRMC,,V,,,,,,,,,,N*53\n$GPGGA,,,,,,0,,,,,,,,*66\n";
        assert!(parse_nmea_snapshot(void_nmea).point.is_none());

        let gsv_block = "\
$GPGSV,2,1,08,03,69,059,18,04,53,167,18,17,45,239,21,01,35,125,,1*69\n\
$GLGSV,1,1,03,84,38,143,21,78,07,032,,70,75,205,,1*74\n";
        let gsv_snap = parse_nmea_snapshot(gsv_block);
        assert!(gsv_snap.point.is_none());
        assert_eq!(gsv_snap.sats_tracking, 4);
        assert_eq!(gsv_snap.sats_in_view, 7);

        let rmc_nmea = "  | $GPRMC,014000.00,A,5135.5316,N,00125.6061,W,0.0,0.0,041226,,,A*7F";
        let pt = parse_nmea_snapshot(rmc_nmea).point.expect("valid RMC should parse");
        assert!((pt.lat - 51.592193).abs() < 0.0001);
        assert!((pt.lon - (-1.426768)).abs() < 0.0001);

        let gns_nmea = "$GNGNS,014000.00,3540.8000,N,13945.6000,E,AAN,08,1.1,40.0,39.0,,*55";
        let tokyo = parse_nmea_snapshot(gns_nmea).point.expect("valid GNS should parse");
        assert!((tokyo.lat - 35.68).abs() < 0.001);
        assert!((tokyo.lon - 139.76).abs() < 0.001);
    }
}

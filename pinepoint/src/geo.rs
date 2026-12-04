//! Geospatial math, Slippy Map tile coordinates, offline regional taxonomy, and ModemManager GPS query.

use serde::{Deserialize, Serialize};
use std::process::{Command, Stdio};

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

/// Query ModemManager (`mmcli -m any --location-get`) for real GPS coordinates when available.
pub fn poll_modem_gps() -> Option<GeoPoint> {
    if std::env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return None;
    }
    let out = Command::new("/usr/bin/mmcli")
        .args(["-m", "any", "--location-get"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout);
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
    match (lat_opt, lon_opt) {
        (Some(lat), Some(lon)) if lat.abs() > 0.0001 || lon.abs() > 0.0001 => {
            Some(GeoPoint { lat, lon })
        }
        _ => None,
    }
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
}

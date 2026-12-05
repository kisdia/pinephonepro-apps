//! Cached OpenStreetMap tile loader with fast nocturnal X-COM blueprint styling.

use crate::geo::{local_offset_meters, GeoPoint};
use crate::tactical::{CoverKind, ENGAGEMENT_HALF_M, GRID_SIZE, TILE_METERS};
use gtk4::cairo;
use gtk4::gdk_pixbuf;
use serde_json::Value;
use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;

pub fn get_tile_cache_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEPOINT_CACHE_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over).join("tiles");
        }
    }
    if let Ok(xdg) = env::var("XDG_CACHE_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinepoint").join("tiles");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".cache").join("pinepoint").join("tiles")
}

pub fn tile_cache_path(zoom: u32, x: u32, y: u32) -> PathBuf {
    get_tile_cache_dir().join(format!("{zoom}_{x}_{y}.png"))
}

/// Fetch an OSM tile into local cache on a background thread (deduplicating in-flight requests).
pub fn fetch_tile_async(
    zoom: u32,
    x: u32,
    y: u32,
    inflight: Arc<Mutex<HashSet<(u32, u32, u32)>>>,
    on_done: impl FnOnce() + Send + 'static,
) {
    if env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return;
    }
    let path = tile_cache_path(zoom, x, y);
    if path.is_file() {
        return;
    }
    {
        let mut g = inflight.lock().unwrap();
        if !g.insert((zoom, x, y)) {
            return;
        }
    }

    thread::spawn(move || {
        let dir = get_tile_cache_dir();
        let _ = fs::create_dir_all(&dir);
        let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
        let url = format!("https://tile.openstreetmap.org/{zoom}/{x}/{y}.png");
        let ok = Command::new("/usr/bin/curl")
            .args([
                "-fsSL",
                "--max-time",
                "6",
                "--connect-timeout",
                "3",
                "-A",
                "PinePoint-PinePhone/0.1 (Mobian)",
                "-o",
            ])
            .arg(&tmp)
            .arg(&url)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success());
        if ok && tmp.is_file() {
            let _ = fs::rename(&tmp, &path);
            inflight.lock().unwrap().remove(&(zoom, x, y));
            on_done();
        } else {
            let _ = fs::remove_file(&tmp);
            inflight.lock().unwrap().remove(&(zoom, x, y));
        }
    });
}

/// Load a cached OSM PNG via GdkPixbuf and transform pixels in a single pass into a nocturnal X-COM tactical blueprint.
pub fn load_stylized_tile_surface(path: &Path) -> Option<cairo::ImageSurface> {
    let pb = gdk_pixbuf::Pixbuf::from_file(path).ok()?;
    let w = pb.width();
    let h = pb.height();
    let n_ch = pb.n_channels() as usize;
    let src_stride = pb.rowstride() as usize;
    if w <= 0 || h <= 0 || n_ch < 3 {
        return None;
    }
    let raw = unsafe { pb.pixels() };
    let uw = w as usize;
    let uh = h as usize;
    let mut bgra = vec![255u8; uw * uh * 4];

    for y in 0..uh {
        let src_row = &raw[y * src_stride..];
        let dst_row = &mut bgra[y * uw * 4..(y + 1) * uw * 4];
        for x in 0..uw {
            let si = x * n_ch;
            let r = src_row[si] as u32;
            let g = src_row[si + 1] as u32;
            let b = src_row[si + 2] as u32;
            let lum = (r * 77 + g * 150 + b * 29) >> 8;

            let di = x * 4;
            if lum >= 232 {
                // Major roads & bright arterial corridors -> glowing tactical cyan
                dst_row[di] = 215; // B
                dst_row[di + 1] = 175; // G
                dst_row[di + 2] = 48; // R
                dst_row[di + 3] = 255;
            } else if lum >= 198 {
                // Building footprints / secondary lanes -> steel-slate tactical outline
                dst_row[di] = 96;
                dst_row[di + 1] = 68;
                dst_row[di + 2] = 34;
                dst_row[di + 3] = 255;
            } else if lum >= 155 && g > r + 8 {
                // Parks & greenery -> subtle muted emerald sectors
                dst_row[di] = 44;
                dst_row[di + 1] = 56;
                dst_row[di + 2] = 18;
                dst_row[di + 3] = 255;
            } else {
                // Deep nocturnal tactical ground
                dst_row[di] = (28 + (lum / 12)).min(55) as u8;
                dst_row[di + 1] = (18 + (lum / 14)).min(42) as u8;
                dst_row[di + 2] = (11 + (lum / 18)).min(32) as u8;
                dst_row[di + 3] = 255;
            }
        }
    }

    cairo::ImageSurface::create_for_data(bgra, cairo::Format::ARgb32, w, h, w * 4).ok()
}

pub fn cover_cache_path(origin: GeoPoint) -> PathBuf {
    let base = get_tile_cache_dir().parent().unwrap_or(Path::new("/tmp")).join("cover");
    let lat_milli = (origin.lat * 1000.0).round() as i64;
    let lon_milli = (origin.lon * 1000.0).round() as i64;
    base.join(format!("overpass_{lat_milli}_{lon_milli}.json"))
}

fn geo_to_tile(origin: GeoPoint, pt: GeoPoint) -> Option<(usize, usize)> {
    let (dx, dy) = local_offset_meters(origin, pt);
    if dx.abs() > ENGAGEMENT_HALF_M || dy.abs() > ENGAGEMENT_HALF_M {
        return None;
    }
    let gx = ((dx + ENGAGEMENT_HALF_M) / TILE_METERS).floor() as isize;
    let gy = ((ENGAGEMENT_HALF_M - dy) / TILE_METERS).floor() as isize;
    if (0..GRID_SIZE as isize).contains(&gx) && (0..GRID_SIZE as isize).contains(&gy) {
        Some((gx as usize, gy as usize))
    } else {
        None
    }
}

/// Parse Overpass JSON (`out geom;`) into real building/barrier cover aligned with the 12x12 sector grid.
pub fn parse_overpass_cover(json_str: &str, origin: GeoPoint) -> Option<[[CoverKind; GRID_SIZE]; GRID_SIZE]> {
    let val: Value = serde_json::from_str(json_str).ok()?;
    let elements = val.get("elements")?.as_array()?;
    let mut grid = [[CoverKind::None; GRID_SIZE]; GRID_SIZE];
    let mut hits = 0usize;

    for el in elements {
        let tags = el.get("tags").and_then(|t| t.as_object());
        let Some(tags) = tags else {
            continue;
        };
        let is_building = tags.contains_key("building");
        let is_half = tags.contains_key("barrier")
            || tags.get("leisure").and_then(|v| v.as_str()) == Some("park")
            || tags.get("landuse").and_then(|v| v.as_str()) == Some("forest");
        if !is_building && !is_half {
            continue;
        }
        let Some(geom) = el.get("geometry").and_then(|g| g.as_array()) else {
            continue;
        };
        let mut pts = Vec::new();
        for node in geom {
            if let (Some(lat), Some(lon)) = (
                node.get("lat").and_then(|v| v.as_f64()),
                node.get("lon").and_then(|v| v.as_f64()),
            ) {
                if let Some((gx, gy)) = geo_to_tile(origin, GeoPoint { lat, lon }) {
                    pts.push((gx, gy));
                }
            }
        }
        if pts.is_empty() {
            continue;
        }
        if is_building {
            let mut min_x = GRID_SIZE;
            let mut max_x = 0usize;
            let mut min_y = GRID_SIZE;
            let mut max_y = 0usize;
            for &(gx, gy) in &pts {
                min_x = min_x.min(gx);
                max_x = max_x.max(gx);
                min_y = min_y.min(gy);
                max_y = max_y.max(gy);
                grid[gy][gx] = CoverKind::Full;
                hits += 1;
            }
            // Fill interior of compact building footprints (up to 3x3 grid tiles)
            if (max_x - min_x) <= 2 && (max_y - min_y) <= 2 {
                for gy in min_y..=max_y {
                    for gx in min_x..=max_x {
                        grid[gy][gx] = CoverKind::Full;
                    }
                }
            }
        } else {
            for (gx, gy) in pts {
                if grid[gy][gx] == CoverKind::None {
                    grid[gy][gx] = CoverKind::Half;
                    hits += 1;
                }
            }
        }
    }

    if hits == 0 {
        return None;
    }

    // Preserve south squad spawn corridor and primary objective tile
    for gy in 8..GRID_SIZE {
        for gx in 4..=7 {
            grid[gy][gx] = CoverKind::None;
        }
    }
    grid[2][6] = CoverKind::None;
    if grid[9][5] == CoverKind::None {
        grid[9][5] = CoverKind::Half;
    }
    if grid[8][6] == CoverKind::None {
        grid[8][6] = CoverKind::Half;
    }
    Some(grid)
}

/// Asynchronously load cached or live Overpass building/barrier cover for the 240m tactical sector.
pub fn fetch_sector_cover_async(
    origin: GeoPoint,
    inflight: Arc<Mutex<HashSet<String>>>,
    on_done: impl FnOnce([[CoverKind; GRID_SIZE]; GRID_SIZE]) + Send + 'static,
) {
    let path = cover_cache_path(origin);
    if path.is_file() {
        if let Ok(raw) = fs::read_to_string(&path) {
            if let Some(grid) = parse_overpass_cover(&raw, origin) {
                on_done(grid);
                return;
            }
        }
    }
    if env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return;
    }
    let key = path.to_string_lossy().to_string();
    {
        let mut g = inflight.lock().unwrap();
        if !g.insert(key.clone()) {
            return;
        }
    }

    thread::spawn(move || {
        let south = origin.lat - 0.0012;
        let north = origin.lat + 0.0012;
        let west = origin.lon - 0.0016;
        let east = origin.lon + 0.0016;
        let query = format!(
            "[out:json][timeout:5];(way[\"building\"]({south:.5},{west:.5},{north:.5},{east:.5});way[\"barrier\"]({south:.5},{west:.5},{north:.5},{east:.5}););out geom;"
        );
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
        let ok = Command::new("/usr/bin/curl")
            .args([
                "-fsSL",
                "--max-time",
                "6",
                "--connect-timeout",
                "3",
                "-A",
                "PinePoint-PinePhone/0.2 (Mobian)",
                "--data-urlencode",
            ])
            .arg(format!("data={query}"))
            .arg("-o")
            .arg(&tmp)
            .arg("https://overpass-api.de/api/interpreter")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success());

        if ok && tmp.is_file() {
            if let Ok(raw) = fs::read_to_string(&tmp) {
                let _ = fs::rename(&tmp, &path);
                inflight.lock().unwrap().remove(&key);
                if let Some(grid) = parse_overpass_cover(&raw, origin) {
                    on_done(grid);
                    return;
                }
                return;
            }
        }
        let _ = fs::remove_file(&tmp);
        inflight.lock().unwrap().remove(&key);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overpass_building_cover_parses_and_keeps_spawn_clear() {
        let origin = GeoPoint {
            lat: 51.5000,
            lon: -0.1000,
        };
        let payload = serde_json::json!({
            "elements": [
                {
                    "type": "way",
                    "tags": {"building": "yes"},
                    "geometry": [
                        {"lat": 51.5002, "lon": -0.1003},
                        {"lat": 51.5003, "lon": -0.1001}
                    ]
                },
                {
                    "type": "way",
                    "tags": {"barrier": "wall"},
                    "geometry": [
                        {"lat": 51.4998, "lon": -0.1004}
                    ]
                }
            ]
        })
        .to_string();

        let grid = parse_overpass_cover(&payload, origin).expect("should parse cover");
        let full_cnt: usize = grid
            .iter()
            .flatten()
            .filter(|&&c| c == CoverKind::Full)
            .count();
        assert!(full_cnt >= 2, "expected building full cover cells");
        assert_eq!(grid[2][6], CoverKind::None, "objective tile stays clear");
        assert_eq!(grid[10][5], CoverKind::None, "spawn lane stays clear");
    }
}

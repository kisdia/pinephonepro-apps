//! Cached OpenStreetMap tile loader with fast nocturnal X-COM blueprint styling.

use gtk4::cairo;
use gtk4::gdk_pixbuf;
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

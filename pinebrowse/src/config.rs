//! Configuration, bookmark persistence, URL normalization, and safe download paths.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

pub const HOME_URI: &str = "pinebrowse://home";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Bookmark {
    pub title: String,
    pub url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct BrowserConfig {
    pub zoom_level: f64,
    pub adblock_enabled: bool,
    pub desktop_mode: bool,
    pub bookmarks: Vec<Bookmark>,
}

impl Default for BrowserConfig {
    fn default() -> Self {
        Self {
            zoom_level: 1.0,
            adblock_enabled: true,
            desktop_mode: false,
            bookmarks: default_bookmarks(),
        }
    }
}

pub fn default_bookmarks() -> Vec<Bookmark> {
    vec![
        Bookmark {
            title: "DuckDuckGo".to_string(),
            url: "https://duckduckgo.com/".to_string(),
        },
        Bookmark {
            title: "Wikipedia".to_string(),
            url: "https://en.m.wikipedia.org/".to_string(),
        },
        Bookmark {
            title: "Mobian Wiki".to_string(),
            url: "https://wiki.mobian-project.org/".to_string(),
        },
        Bookmark {
            title: "OpenStreetMap".to_string(),
            url: "https://www.openstreetmap.org/".to_string(),
        },
    ]
}

fn home_dir() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/home/mobian"))
}

pub fn get_config_dir() -> PathBuf {
    if let Some(ov) = env::var_os("PINEBROWSE_CONFIG_DIR") {
        if !ov.is_empty() {
            return PathBuf::from(ov);
        }
    }
    if let Some(xdg) = env::var_os("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinebrowse");
        }
    }
    home_dir().join(".config").join("pinebrowse")
}

pub fn get_data_dir() -> PathBuf {
    if let Some(ov) = env::var_os("PINEBROWSE_DATA_DIR") {
        if !ov.is_empty() {
            return PathBuf::from(ov);
        }
    }
    if let Some(xdg) = env::var_os("XDG_DATA_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinebrowse");
        }
    }
    home_dir().join(".local").join("share").join("pinebrowse")
}

pub fn get_cache_dir() -> PathBuf {
    if let Some(ov) = env::var_os("PINEBROWSE_CACHE_DIR") {
        if !ov.is_empty() {
            return PathBuf::from(ov);
        }
    }
    if let Some(xdg) = env::var_os("XDG_CACHE_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinebrowse");
        }
    }
    home_dir().join(".cache").join("pinebrowse")
}

pub fn downloads_dir() -> PathBuf {
    if let Some(xdg) = env::var_os("XDG_DOWNLOAD_DIR") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg);
        }
    }
    home_dir().join("Downloads")
}

fn config_file() -> PathBuf {
    get_config_dir().join("config.json")
}

pub fn load_config() -> BrowserConfig {
    let path = config_file();
    let Ok(raw) = fs::read_to_string(&path) else {
        return BrowserConfig::default();
    };
    let Ok(mut cfg) = serde_json::from_str::<BrowserConfig>(&raw) else {
        return BrowserConfig::default();
    };
    if !cfg.zoom_level.is_finite() {
        cfg.zoom_level = 1.0;
    } else {
        cfg.zoom_level = cfg.zoom_level.clamp(0.5, 1.8);
    }
    cfg.bookmarks.retain(|b| !b.url.trim().is_empty());
    for bm in &mut cfg.bookmarks {
        if bm.title.trim().is_empty() {
            bm.title = bm.url.clone();
        }
    }
    cfg
}

pub fn save_config(cfg: &BrowserConfig) {
    let dir = get_config_dir();
    if fs::create_dir_all(&dir).is_err() {
        return;
    }
    let _ = fs::set_permissions(&dir, fs::Permissions::from_mode(0o700));
    let path = config_file();
    let tmp = dir.join("config.tmp");
    if let Ok(json) = serde_json::to_string_pretty(cfg) {
        if fs::write(&tmp, format!("{json}\n")).is_ok() {
            let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
            let _ = fs::rename(&tmp, &path);
        }
    }
}

fn percent_encode_query(input: &str) -> String {
    let mut out = String::with_capacity(input.len() * 2);
    for b in input.as_bytes() {
        match *b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(*b as char);
            }
            b' ' => out.push('+'),
            other => {
                out.push('%');
                let hex = b"0123456789ABCDEF";
                out.push(hex[(other >> 4) as usize] as char);
                out.push(hex[(other & 0x0F) as usize] as char);
            }
        }
    }
    out
}

/// Turn an address-bar entry into a navigable URI or DuckDuckGo search URL.
pub fn normalize_input_to_url(raw: &str) -> String {
    let text = raw.trim();
    if text.is_empty() || text == HOME_URI {
        return HOME_URI.to_string();
    }
    if let Some((scheme, _)) = text.split_once(':') {
        let s = scheme.to_ascii_lowercase();
        if matches!(s.as_str(), "http" | "https" | "about" | "file") {
            return text.to_string();
        }
    }
    if !text.contains(' ') && (text.contains('.') || text.starts_with("localhost")) {
        return format!("https://{text}");
    }
    format!("https://duckduckgo.com/?q={}", percent_encode_query(text))
}

pub fn url_host(url: &str) -> &str {
    let after_scheme = url
        .split_once("://")
        .map(|(_, rest)| rest)
        .unwrap_or(url);
    after_scheme.split('/').next().unwrap_or("")
}

pub fn html_escape(input: &str) -> String {
    let mut out = String::with_capacity(input.len() + 8);
    for ch in input.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            c => out.push(c),
        }
    }
    out
}

pub fn next_unique_download_path(dir: &Path, suggested: &str) -> PathBuf {
    let base = Path::new(suggested.trim())
        .file_name()
        .and_then(|s| s.to_str())
        .filter(|s| !s.is_empty())
        .unwrap_or("download.bin");
    let candidate = dir.join(base);
    if !candidate.exists() {
        return candidate;
    }
    let stem = Path::new(base)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("download");
    let ext = Path::new(base)
        .extension()
        .and_then(|s| s.to_str())
        .map(|e| format!(".{e}"))
        .unwrap_or_default();
    let mut idx = 1usize;
    loop {
        let next = dir.join(format!("{stem}_{idx}{ext}"));
        if !next.exists() {
            return next;
        }
        idx += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    static ENV_LOCK: Mutex<()> = Mutex::new(());

    #[test]
    fn url_normalization() {
        assert_eq!(normalize_input_to_url(""), HOME_URI);
        assert_eq!(normalize_input_to_url("  pinebrowse://home  "), HOME_URI);
        assert_eq!(
            normalize_input_to_url("https://example.org/test"),
            "https://example.org/test"
        );
        assert_eq!(
            normalize_input_to_url("wiki.mobian-project.org"),
            "https://wiki.mobian-project.org"
        );
        assert_eq!(
            normalize_input_to_url("localhost:8080"),
            "https://localhost:8080"
        );
        assert_eq!(
            normalize_input_to_url("pinephone pro linux"),
            "https://duckduckgo.com/?q=pinephone+pro+linux"
        );
    }

    #[test]
    fn config_round_trip_and_mode() {
        let _guard = ENV_LOCK.lock().unwrap();
        let tmp = env::temp_dir().join(format!("pinebrowse_cfg_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        unsafe {
            env::set_var("PINEBROWSE_CONFIG_DIR", &tmp);
        }
        let mut cfg = load_config();
        assert_eq!(cfg.bookmarks.len(), 4);
        cfg.zoom_level = 1.15;
        cfg.desktop_mode = true;
        save_config(&cfg);

        let loaded = load_config();
        assert!((loaded.zoom_level - 1.15).abs() < 1e-6);
        assert!(loaded.desktop_mode);
        let mode = fs::metadata(tmp.join("config.json"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600);
        unsafe {
            env::remove_var("PINEBROWSE_CONFIG_DIR");
        }
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn unique_download_collisions() {
        let tmp = env::temp_dir().join(format!("pinebrowse_dl_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let p1 = next_unique_download_path(&tmp, "../../report.pdf");
        assert_eq!(p1.file_name().unwrap(), "report.pdf");
        fs::write(&p1, b"a").unwrap();
        let p2 = next_unique_download_path(&tmp, "report.pdf");
        assert_eq!(p2.file_name().unwrap(), "report_1.pdf");
        let _ = fs::remove_dir_all(&tmp);
    }
}

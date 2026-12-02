//! Persistent reading state & recent document history for PinePDF.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

const MAX_RECENTS: usize = 15;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FitMode {
    Width,
    Page,
    Custom,
}

impl Default for FitMode {
    fn default() -> Self {
        Self::Width
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct RecentDocument {
    pub path: String,
    pub title: String,
    pub page: usize,
    pub page_count: usize,
    pub zoom: f64,
    pub fit_mode: FitMode,
    pub rotation: i32,
    pub night_mode: bool,
}

impl Default for RecentDocument {
    fn default() -> Self {
        Self {
            path: String::new(),
            title: String::new(),
            page: 0,
            page_count: 1,
            zoom: 1.0,
            fit_mode: FitMode::Width,
            rotation: 0,
            night_mode: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct AppState {
    pub recents: Vec<RecentDocument>,
}

pub fn get_config_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEPDF_CONFIG_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinepdf");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".config").join("pinepdf")
}

pub fn load_state() -> AppState {
    let path = get_config_dir().join("state.json");
    let Ok(raw) = fs::read_to_string(&path) else {
        return AppState::default();
    };
    serde_json::from_str(&raw).unwrap_or_default()
}

pub fn save_state(state: &AppState) -> std::io::Result<()> {
    let dir = get_config_dir();
    fs::create_dir_all(&dir)?;
    let path = dir.join("state.json");
    let tmp = dir.join(format!("state.{}.tmp", std::process::id()));
    let json = serde_json::to_string_pretty(state)?;
    fs::write(&tmp, json)?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, &path)?;
    Ok(())
}

impl AppState {
    pub fn find_recent(&self, path: &Path) -> Option<&RecentDocument> {
        let key = path.to_string_lossy();
        self.recents.iter().find(|r| r.path == key)
    }

    pub fn upsert_recent(&mut self, entry: RecentDocument) {
        self.recents.retain(|r| r.path != entry.path);
        self.recents.insert(0, entry);
        self.recents.truncate(MAX_RECENTS);
    }

    pub fn remove_recent(&mut self, path: &str) {
        self.recents.retain(|r| r.path != path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn state_round_trip_and_recent_cap() {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let tmp = std::env::temp_dir().join(format!("pinepdf_cfg_{}_{}", std::process::id(), ts));
        env::set_var("PINEPDF_CONFIG_DIR", &tmp);

        let mut st = AppState::default();
        for i in 0..20 {
            st.upsert_recent(RecentDocument {
                path: format!("/tmp/doc_{i}.pdf"),
                title: format!("Doc {i}"),
                page: i,
                page_count: 50,
                zoom: 1.25,
                fit_mode: FitMode::Custom,
                rotation: 90,
                night_mode: i % 2 == 0,
            });
        }
        save_state(&st).expect("save state");
        let loaded = load_state();
        assert_eq!(loaded.recents.len(), MAX_RECENTS);
        assert_eq!(loaded.recents[0].path, "/tmp/doc_19.pdf");
        assert_eq!(loaded.recents[0].page, 19);
        assert_eq!(loaded.recents[0].rotation, 90);

        let _ = fs::remove_dir_all(&tmp);
        env::remove_var("PINEPDF_CONFIG_DIR");
    }
}

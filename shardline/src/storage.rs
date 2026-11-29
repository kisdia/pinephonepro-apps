//! Atomic local persistence (~/.local/share/shardline/{state.json,events.jsonl,identity.json}).

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::identity::{PlayerIdentity, load_or_create_identity};
use crate::sim::WorldState;

pub fn default_data_dir() -> PathBuf {
    if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
        if !xdg.trim().is_empty() {
            return PathBuf::from(xdg).join("shardline");
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join(".local/share/shardline");
    }
    PathBuf::from("/tmp/shardline")
}

pub fn load_world_with_identity(dir: &Path) -> (WorldState, PlayerIdentity) {
    let identity = load_or_create_identity(dir);
    let mut world = load_world(dir);
    world.bind_identity(&identity);
    (world, identity)
}

pub fn load_world(dir: &Path) -> WorldState {
    let state_path = dir.join("state.json");
    if let Ok(raw) = fs::read_to_string(&state_path) {
        if let Ok(world) = serde_json::from_str::<WorldState>(&raw) {
            return world;
        }
    }
    WorldState::new_genesis()
}

pub fn save_world(state: &WorldState, dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| format!("create_dir_all: {e}"))?;
    let state_path = dir.join("state.json");
    let tmp_path = dir.join("state.json.tmp");
    let json = serde_json::to_string_pretty(state).map_err(|e| format!("serialize: {e}"))?;
    fs::write(&tmp_path, json).map_err(|e| format!("write tmp: {e}"))?;
    fs::rename(&tmp_path, &state_path).map_err(|e| format!("rename: {e}"))?;

    // Append only unseen hash-chained events to events.jsonl
    let log_path = dir.join("events.jsonl");
    let existing_lines = fs::read_to_string(&log_path)
        .map(|s| s.lines().count())
        .unwrap_or(0);
    if state.event_chain.len() > existing_lines {
        let mut f = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
            .map_err(|e| format!("open events.jsonl: {e}"))?;
        for env in &state.event_chain[existing_lines..] {
            let line = serde_json::to_string(env).map_err(|e| format!("event json: {e}"))?;
            writeln!(f, "{line}").map_err(|e| format!("write event: {e}"))?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sim::verify_event_chain;

    #[test]
    fn atomic_save_and_reload_round_trip() {
        let dir = std::env::temp_dir().join(format!("shardline_test_v2_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);

        let (mut w, id) = load_world_with_identity(&dir);
        w.scan_current_sector(Some(&id));
        w.build_outpost(Some(&id), 2, 2).unwrap();
        save_world(&w, &dir).unwrap();

        let (loaded, id2) = load_world_with_identity(&dir);
        assert_eq!(id.player_id, id2.player_id);
        assert_eq!(loaded.outposts.len(), 1);
        assert_eq!(loaded.event_chain.len(), w.event_chain.len());
        assert!(verify_event_chain(&loaded.event_chain));

        let _ = fs::remove_dir_all(&dir);
    }
}

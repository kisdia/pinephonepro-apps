//! Persistent configuration and saved MP4 clip management for PineGuard.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CameraFacing {
    Rear,
    Front,
}

impl Default for CameraFacing {
    fn default() -> Self {
        Self::Rear
    }
}

impl CameraFacing {
    pub fn from_index(idx: u32) -> Self {
        match idx {
            1 => Self::Front,
            _ => Self::Rear,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::Rear => 0,
            Self::Front => 1,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Sensitivity {
    Low,
    Medium,
    High,
}

impl Default for Sensitivity {
    fn default() -> Self {
        Self::Medium
    }
}

impl Sensitivity {
    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::Low,
            2 => Self::High,
            _ => Self::Medium,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::Low => 0,
            Self::Medium => 1,
            Self::High => 2,
        }
    }

    /// Returns the per-pixel luma difference threshold (`0..=255`).
    pub fn pixel_diff_threshold(self) -> u8 {
        match self {
            Self::Low => 28,
            Self::Medium => 22,
            Self::High => 16,
        }
    }
}

/// Sanitize a user-entered phone number: trim whitespace, keep at most one leading '+',
/// keep only ASCII digits, and cap length at 20 characters.
pub fn sanitize_phone_number(raw: &str) -> String {
    let trimmed = raw.trim();
    let mut out = String::with_capacity(trimmed.len().min(20));
    if trimmed.starts_with('+') {
        out.push('+');
    }
    for ch in trimmed.chars() {
        if ch.is_ascii_digit() {
            out.push(ch);
            if out.len() >= 20 {
                break;
            }
        }
    }
    out
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct PineGuardConfig {
    pub facing: CameraFacing,
    pub sensitivity: Sensitivity,
    pub motion_threshold_pct: f64,
    pub arm_delay_secs: u16,
    pub record_audio: bool,
    pub post_motion_secs: u16,
    pub max_clip_secs: u16,
    pub keep_awake: bool,
    pub max_clips: usize,
    pub notify_on_motion: bool,
    pub voice_alert: bool,
    pub sms_alert_enabled: bool,
    pub sms_phone_number: String,
    pub sms_cooldown_secs: u16,
}

impl Default for PineGuardConfig {
    fn default() -> Self {
        Self {
            facing: CameraFacing::Rear,
            sensitivity: Sensitivity::Medium,
            motion_threshold_pct: 5.0,
            arm_delay_secs: 0,
            record_audio: true,
            post_motion_secs: 10,
            max_clip_secs: 120,
            keep_awake: true,
            max_clips: 50,
            notify_on_motion: true,
            voice_alert: false,
            sms_alert_enabled: false,
            sms_phone_number: String::new(),
            sms_cooldown_secs: 120,
        }
    }
}

impl PineGuardConfig {
    pub fn sanitize(&mut self) {
        if !self.motion_threshold_pct.is_finite() {
            self.motion_threshold_pct = 5.0;
        }
        self.motion_threshold_pct = self.motion_threshold_pct.clamp(1.0, 80.0);
        self.arm_delay_secs = self.arm_delay_secs.clamp(0, 120);
        self.post_motion_secs = self.post_motion_secs.clamp(5, 60);
        self.max_clip_secs = self.max_clip_secs.clamp(20, 300);
        self.max_clips = self.max_clips.clamp(5, 200);
        self.sms_cooldown_secs = self.sms_cooldown_secs.clamp(30, 3600);
        self.sms_phone_number = sanitize_phone_number(&self.sms_phone_number);
    }
}

pub fn get_config_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEGUARD_CONFIG_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pineguard");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".config").join("pineguard")
}

pub fn get_videos_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEGUARD_VIDEOS_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join("Videos").join("PineGuard")
}

pub fn load_config() -> PineGuardConfig {
    let path = get_config_dir().join("config.json");
    let mut cfg: PineGuardConfig = fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    cfg.sanitize();
    cfg
}

pub fn save_config(cfg: &PineGuardConfig) -> std::io::Result<()> {
    let dir = get_config_dir();
    fs::create_dir_all(&dir)?;
    let path = dir.join("config.json");
    let tmp = dir.join(format!("config.{}.tmp", std::process::id()));
    let json = serde_json::to_string_pretty(cfg)?;
    fs::write(&tmp, json)?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, &path)?;
    Ok(())
}

#[derive(Debug, Clone)]
pub struct SavedClip {
    pub path: PathBuf,
    pub name: String,
    pub size_bytes: u64,
}

pub fn list_saved_clips() -> Vec<SavedClip> {
    let dir = get_videos_dir();
    let Ok(entries) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    let mut clips: Vec<SavedClip> = entries
        .filter_map(|e| e.ok())
        .filter_map(|ent| {
            let p = ent.path();
            if p.is_file()
                && p.extension()
                    .and_then(|s| s.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("mp4"))
            {
                let size_bytes = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
                let name = p
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default();
                Some(SavedClip {
                    path: p,
                    name,
                    size_bytes,
                })
            } else {
                None
            }
        })
        .collect();
    // Filename carries SEC_YYYYMMDD_HHMMSS timestamp; reverse sort puts newest first
    clips.sort_by(|a, b| b.name.cmp(&a.name));
    clips
}

/// Remove oldest MP4 clips beyond `max_keep` so stationary overnight recording cannot fill disk.
pub fn prune_old_clips(max_keep: usize) -> usize {
    let clips = list_saved_clips();
    if clips.len() <= max_keep {
        return 0;
    }
    let mut removed = 0;
    for old in clips.into_iter().skip(max_keep) {
        if fs::remove_file(&old.path).is_ok() {
            removed += 1;
        }
    }
    removed
}

pub fn new_clip_path() -> PathBuf {
    let dir = get_videos_dir();
    let _ = fs::create_dir_all(&dir);
    let stamp = local_timestamp_compact();
    let mut cand = dir.join(format!("SEC_{stamp}.mp4"));
    let mut idx = 1usize;
    while cand.exists() {
        cand = dir.join(format!("SEC_{stamp}_{idx}.mp4"));
        idx += 1;
    }
    cand
}

fn local_timestamp_compact() -> String {
    use std::ffi::c_long;
    #[repr(C)]
    struct Tm {
        tm_sec: i32,
        tm_min: i32,
        tm_hour: i32,
        tm_mday: i32,
        tm_mon: i32,
        tm_year: i32,
        tm_wday: i32,
        tm_yday: i32,
        tm_isdst: i32,
        tm_gmtoff: c_long,
        tm_zone: *const i8,
    }
    extern "C" {
        fn time(tloc: *mut c_long) -> c_long;
        fn localtime_r(timep: *const c_long, result: *mut Tm) -> *mut Tm;
    }
    unsafe {
        let mut now: c_long = 0;
        time(&mut now);
        let mut tm = std::mem::zeroed::<Tm>();
        if localtime_r(&now, &mut tm).is_null() {
            return format!("{now}");
        }
        format!(
            "{:04}{:02}{:02}_{:02}{:02}{:02}",
            tm.tm_year + 1900,
            tm.tm_mon + 1,
            tm.tm_mday,
            tm.tm_hour,
            tm.tm_min,
            tm.tm_sec
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn config_and_clip_retention_work_cleanly() {
        let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let base = std::env::temp_dir().join(format!("pineguard_cfg_{}_{}", std::process::id(), ts));
        let cfg_dir = base.join("cfg");
        let vid_dir = base.join("vids");
        env::set_var("PINEGUARD_CONFIG_DIR", &cfg_dir);
        env::set_var("PINEGUARD_VIDEOS_DIR", &vid_dir);

        let mut cfg = PineGuardConfig::default();
        cfg.facing = CameraFacing::Front;
        cfg.sensitivity = Sensitivity::High;
        cfg.motion_threshold_pct = 20.0;
        cfg.arm_delay_secs = 45;
        cfg.sms_alert_enabled = true;
        cfg.sms_phone_number = " +44 7700-900 123 ".to_string();
        cfg.sms_cooldown_secs = 180;
        cfg.max_clips = 3;
        cfg.sanitize();
        save_config(&cfg).expect("save config");
        let loaded = load_config();
        assert_eq!(loaded.facing, CameraFacing::Front);
        assert_eq!(loaded.sensitivity, Sensitivity::High);
        assert!((loaded.motion_threshold_pct - 20.0).abs() < 1e-6);
        assert_eq!(loaded.arm_delay_secs, 45);
        assert!(loaded.sms_alert_enabled);
        assert_eq!(loaded.sms_phone_number, "+447700900123");
        assert_eq!(loaded.sms_cooldown_secs, 180);

        // Verify clamping bounds
        let mut extreme = PineGuardConfig::default();
        extreme.motion_threshold_pct = f64::NAN;
        extreme.arm_delay_secs = 999;
        extreme.sms_cooldown_secs = 5;
        extreme.sanitize();
        assert!((extreme.motion_threshold_pct - 5.0).abs() < 1e-6);
        assert_eq!(extreme.arm_delay_secs, 120);
        assert_eq!(extreme.sms_cooldown_secs, 30);

        fs::create_dir_all(&vid_dir).unwrap();
        for i in 1..=5 {
            fs::write(vid_dir.join(format!("SEC_20261202_00000{i}.mp4")), b"test").unwrap();
        }
        let pruned = prune_old_clips(3);
        assert_eq!(pruned, 2);
        let remaining = list_saved_clips();
        assert_eq!(remaining.len(), 3);
        assert_eq!(remaining[0].name, "SEC_20261202_000005.mp4");

        let _ = fs::remove_dir_all(&base);
        env::remove_var("PINEGUARD_CONFIG_DIR");
        env::remove_var("PINEGUARD_VIDEOS_DIR");
    }

    #[test]
    fn phone_number_sanitization_strips_unsafe_chars() {
        assert_eq!(sanitize_phone_number("+44 7700-900 123"), "+447700900123");
        assert_eq!(sanitize_phone_number("07700'900,123"), "07700900123");
        assert_eq!(sanitize_phone_number("'; rm -rf /"), "");
    }
}

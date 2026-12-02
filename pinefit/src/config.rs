//! Persistent configuration, weekly schedule, and session progress for PineFit.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;

pub const DAY_NAMES: [&str; 7] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
pub const DAY_LONG: [&str; 7] = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Intensity {
    Gentle,
    Moderate,
    Intense,
}

impl Default for Intensity {
    fn default() -> Self {
        Self::Moderate
    }
}

impl Intensity {
    pub fn label(self) -> &'static str {
        match self {
            Self::Gentle => "Gentle",
            Self::Moderate => "Moderate",
            Self::Intense => "Intense",
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::Gentle,
            2 => Self::Intense,
            _ => Self::Moderate,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::Gentle => 0,
            Self::Moderate => 1,
            Self::Intense => 2,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Focus {
    FullBody,
    CardioHiit,
    UpperCore,
    LowerBody,
    StretchMobility,
}

impl Default for Focus {
    fn default() -> Self {
        Self::FullBody
    }
}

impl Focus {
    pub fn label(self) -> &'static str {
        match self {
            Self::FullBody => "Full Body",
            Self::CardioHiit => "Cardio & HIIT",
            Self::UpperCore => "Upper & Core",
            Self::LowerBody => "Lower Body",
            Self::StretchMobility => "Stretch & Mobility",
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            1 => Self::CardioHiit,
            2 => Self::UpperCore,
            3 => Self::LowerBody,
            4 => Self::StretchMobility,
            _ => Self::FullBody,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::FullBody => 0,
            Self::CardioHiit => 1,
            Self::UpperCore => 2,
            Self::LowerBody => 3,
            Self::StretchMobility => 4,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SessionMode {
    IndoorAll,
    IndoorStanding,
    IndoorMat,
    OutdoorWalkRun,
}

impl Default for SessionMode {
    fn default() -> Self {
        Self::IndoorAll
    }
}

impl SessionMode {
    pub fn label(self) -> &'static str {
        match self {
            Self::IndoorAll => "Indoors (Standing & Mat)",
            Self::IndoorStanding => "Indoors (Standing Only)",
            Self::IndoorMat => "Indoors (Mat / Floor)",
            Self::OutdoorWalkRun => "Outdoors (Walk / Run)",
        }
    }

    pub fn from_index(idx: u32) -> Self {
        match idx {
            1 => Self::IndoorStanding,
            2 => Self::IndoorMat,
            3 => Self::OutdoorWalkRun,
            _ => Self::IndoorAll,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::IndoorAll => 0,
            Self::IndoorStanding => 1,
            Self::IndoorMat => 2,
            Self::OutdoorWalkRun => 3,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MusicMode {
    BuiltInBeat,
    MusicFolder,
    ExternalOnly,
}

impl Default for MusicMode {
    fn default() -> Self {
        Self::BuiltInBeat
    }
}

impl MusicMode {
    pub fn from_index(idx: u32) -> Self {
        match idx {
            0 => Self::BuiltInBeat,
            1 => Self::MusicFolder,
            _ => Self::ExternalOnly,
        }
    }

    pub fn to_index(self) -> u32 {
        match self {
            Self::BuiltInBeat => 0,
            Self::MusicFolder => 1,
            Self::ExternalOnly => 2,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionTime {
    pub hour: u8,
    pub minute: u8,
}

impl Default for SessionTime {
    fn default() -> Self {
        Self { hour: 8, minute: 0 }
    }
}

impl SessionTime {
    pub fn clamped(self) -> Self {
        Self {
            hour: self.hour.min(23),
            minute: self.minute.min(59),
        }
    }

    pub fn format_hhmm(self) -> String {
        let s = self.clamped();
        format!("{:02}:{:02}", s.hour, s.minute)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct PineFitConfig {
    pub intensity: Intensity,
    pub focus: Focus,
    pub session_mode: SessionMode,
    pub has_weights: bool,
    pub has_elastic: bool,
    pub duration_mins: u16,
    pub work_secs: u16,
    pub rest_secs: u16,
    pub sessions_per_day: u8,
    pub sessions_per_week: u8,
    pub active_days: [bool; 7],
    pub alarm_enabled: bool,
    pub session_times: Vec<SessionTime>,
    pub voice_enabled: bool,
    pub beeps_enabled: bool,
    pub music_mode: MusicMode,
    pub music_dir: String,
    pub music_volume: u8,
    pub week_completions: [u8; 7],
    pub total_sessions_done: u32,
    pub points: u64,
    pub stars: u32,
    pub total_minutes: u32,
    pub current_streak_days: u32,
    pub best_streak_days: u32,
    pub last_workout_day_num: u32,
    pub outdoor_sessions_done: u32,
    pub mat_sessions_done: u32,
    pub equipment_sessions_done: u32,
    pub unlocked_achievements: Vec<String>,
}

impl Default for PineFitConfig {
    fn default() -> Self {
        let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
        Self {
            intensity: Intensity::Moderate,
            focus: Focus::FullBody,
            session_mode: SessionMode::IndoorAll,
            has_weights: false,
            has_elastic: false,
            duration_mins: 15,
            work_secs: 40,
            rest_secs: 15,
            sessions_per_day: 1,
            sessions_per_week: 5,
            active_days: [true, true, true, true, true, false, false],
            alarm_enabled: false,
            session_times: vec![
                SessionTime { hour: 7, minute: 30 },
                SessionTime { hour: 12, minute: 30 },
                SessionTime { hour: 17, minute: 30 },
                SessionTime { hour: 20, minute: 0 },
            ],
            voice_enabled: true,
            beeps_enabled: true,
            music_mode: MusicMode::BuiltInBeat,
            music_dir: PathBuf::from(home).join("Music").to_string_lossy().into_owned(),
            music_volume: 45,
            week_completions: [0; 7],
            total_sessions_done: 0,
            points: 0,
            stars: 0,
            total_minutes: 0,
            current_streak_days: 0,
            best_streak_days: 0,
            last_workout_day_num: 0,
            outdoor_sessions_done: 0,
            mat_sessions_done: 0,
            equipment_sessions_done: 0,
            unlocked_achievements: Vec::new(),
        }
    }
}

impl PineFitConfig {
    /// Enforce sensible bounds and keep `active_days` and `session_times` consistent.
    pub fn sanitize(&mut self) {
        self.duration_mins = self.duration_mins.clamp(3, 60);
        self.work_secs = self.work_secs.clamp(10, 120);
        self.rest_secs = self.rest_secs.clamp(5, 60);
        self.sessions_per_day = self.sessions_per_day.clamp(1, 4);
        self.sessions_per_week = self.sessions_per_week.clamp(1, 7);
        self.music_volume = self.music_volume.clamp(5, 100);

        let default_slots = [
            SessionTime { hour: 7, minute: 30 },
            SessionTime { hour: 12, minute: 30 },
            SessionTime { hour: 17, minute: 30 },
            SessionTime { hour: 20, minute: 0 },
        ];
        while self.session_times.len() < 4 {
            let idx = self.session_times.len();
            self.session_times.push(default_slots[idx]);
        }
        self.session_times.truncate(4);
        for slot in &mut self.session_times {
            *slot = slot.clamped();
        }
    }

    /// Update `active_days` checkboxes to match the requested number of training days per week.
    pub fn apply_sessions_per_week(&mut self, target: u8) {
        let target = target.clamp(1, 7);
        self.sessions_per_week = target;
        // Standard balanced spacing templates per weekly target
        self.active_days = match target {
            1 => [true, false, false, false, false, false, false],
            2 => [true, false, false, true, false, false, false],
            3 => [true, false, true, false, true, false, false],
            4 => [true, true, false, true, true, false, false],
            5 => [true, true, true, true, true, false, false],
            6 => [true, true, true, true, true, true, false],
            _ => [true, true, true, true, true, true, true],
        };
    }

    pub fn active_day_count(&self) -> u8 {
        self.active_days.iter().filter(|&&on| on).count() as u8
    }

    pub fn active_session_times(&self) -> &[SessionTime] {
        let n = (self.sessions_per_day as usize).clamp(1, self.session_times.len());
        &self.session_times[..n]
    }
}

pub fn get_config_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEFIT_CONFIG_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinefit");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".config").join("pinefit")
}

pub fn get_cache_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEFIT_CACHE_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CACHE_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinefit");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".cache").join("pinefit")
}

pub fn load_config() -> PineFitConfig {
    let path = get_config_dir().join("config.json");
    let mut cfg: PineFitConfig = fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    cfg.sanitize();
    cfg
}

pub fn save_config(cfg: &PineFitConfig) -> std::io::Result<()> {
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

fn current_local_clock() -> Option<(i32, i64, i64)> {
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
            return None;
        }
        Some((tm.tm_wday, now as i64, tm.tm_gmtoff as i64))
    }
}

/// Returns today's weekday index (0 = Mon .. 6 = Sun) using libc localtime.
pub fn current_weekday_index() -> usize {
    let Some((wday, _, _)) = current_local_clock() else {
        return 0;
    };
    match wday {
        0 => 6,
        w @ 1..=6 => (w - 1) as usize,
        _ => 0,
    }
}

/// Returns a monotonic local calendar day number for accurate streak tracking across years.
pub fn current_local_day_number() -> u32 {
    let Some((_, now, gmtoff)) = current_local_clock() else {
        return 1;
    };
    ((now + gmtoff).div_euclid(86_400)).max(1) as u32
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn config_round_trip_and_sanitization() {
        let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let tmp = std::env::temp_dir().join(format!("pinefit_cfg_{}_{}", std::process::id(), ts));
        env::set_var("PINEFIT_CONFIG_DIR", &tmp);

        let mut cfg = PineFitConfig::default();
        cfg.intensity = Intensity::Intense;
        cfg.session_mode = SessionMode::OutdoorWalkRun;
        cfg.has_weights = true;
        cfg.has_elastic = true;
        cfg.points = 340;
        cfg.stars = 5;
        cfg.duration_mins = 25;
        cfg.sessions_per_day = 3;
        cfg.apply_sessions_per_week(4);
        cfg.alarm_enabled = true;
        cfg.sanitize();
        save_config(&cfg).expect("save config");

        let loaded = load_config();
        assert_eq!(loaded.intensity, Intensity::Intense);
        assert_eq!(loaded.session_mode, SessionMode::OutdoorWalkRun);
        assert!(loaded.has_weights && loaded.has_elastic);
        assert_eq!(loaded.points, 340);
        assert_eq!(loaded.stars, 5);
        assert_eq!(loaded.duration_mins, 25);
        assert_eq!(loaded.sessions_per_day, 3);
        assert_eq!(loaded.active_day_count(), 4);
        assert_eq!(loaded.active_session_times().len(), 3);
        assert!(loaded.alarm_enabled);

        let _ = fs::remove_dir_all(&tmp);
        env::remove_var("PINEFIT_CONFIG_DIR");
    }
}

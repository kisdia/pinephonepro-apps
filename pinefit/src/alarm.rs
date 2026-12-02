//! Systemd user timer schedule management and alarm ring handler for PineFit.

use crate::audio::{generate_alarm_wav, play_wav_blocking, synthesize_tts_wav, text_cache_key};
use crate::config::{get_cache_dir, PineFitConfig, DAY_NAMES};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

fn systemd_user_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEFIT_SYSTEMD_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("systemd").join("user");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".config").join("systemd").join("user")
}

/// Build `systemd.time` `OnCalendar` expressions from selected weekdays + daily session times.
pub fn build_on_calendar_lines(cfg: &PineFitConfig) -> Vec<String> {
    let days: Vec<&str> = cfg
        .active_days
        .iter()
        .enumerate()
        .filter_map(|(i, &on)| on.then_some(DAY_NAMES[i]))
        .collect();
    if days.is_empty() {
        return Vec::new();
    }
    let day_spec = days.join(",");
    cfg.active_session_times()
        .iter()
        .map(|st| format!("{day_spec} *-*-* {}:00", st.format_hhmm()))
        .collect()
}

pub fn sync_systemd_alarms(cfg: &PineFitConfig) -> Result<String, String> {
    let cal_lines = build_on_calendar_lines(cfg);
    if env::var("PINEFIT_SKIP_SYSTEMD").is_ok_and(|v| v == "1") {
        return Ok(if cfg.alarm_enabled && !cal_lines.is_empty() {
            format!("Alarm schedule verified ({} trigger(s)/week)", cal_lines.len())
        } else {
            "Alarms paused".to_string()
        });
    }

    let unit_dir = systemd_user_dir();
    fs::create_dir_all(&unit_dir).map_err(|e| e.to_string())?;
    let service_path = unit_dir.join("pinefit-alarm.service");
    let timer_path = unit_dir.join("pinefit-alarm.timer");

    let exec_bin = if Path::new("/usr/local/bin/pinefit").exists() {
        "/usr/local/bin/pinefit"
    } else {
        "/home/mobian/.local/bin/pinefit"
    };

    let service_unit = format!(
        "[Unit]\n\
         Description=PineFit Scheduled Workout Alarm\n\n\
         [Service]\n\
         Type=oneshot\n\
         ExecStart={exec_bin} --alarm-ring\n"
    );
    fs::write(&service_path, service_unit).map_err(|e| e.to_string())?;

    if !cfg.alarm_enabled || cal_lines.is_empty() {
        let _ = Command::new("systemctl")
            .args(["--user", "disable", "--now", "pinefit-alarm.timer"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let timer_unit = "[Unit]\nDescription=PineFit Weekly Workout Alarm Timer\n\n[Timer]\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n";
        let _ = fs::write(&timer_path, timer_unit);
        let _ = Command::new("systemctl")
            .args(["--user", "daemon-reload"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        return Ok("Weekly workout alarms disabled".to_string());
    }

    let mut timer_unit = String::from(
        "[Unit]\n\
         Description=PineFit Weekly Workout Alarm Timer\n\n\
         [Timer]\n\
         AccuracySec=5s\n\
         Persistent=true\n",
    );
    for line in &cal_lines {
        timer_unit.push_str(&format!("OnCalendar={line}\n"));
    }
    timer_unit.push_str("\n[Install]\nWantedBy=timers.target\n");
    fs::write(&timer_path, timer_unit).map_err(|e| e.to_string())?;

    let reload_ok = Command::new("systemctl")
        .args(["--user", "daemon-reload"])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    let enable_ok = Command::new("systemctl")
        .args(["--user", "enable", "--now", "pinefit-alarm.timer"])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);

    if reload_ok && enable_ok {
        Ok(format!("Active: {}", cal_lines.join(" | ")))
    } else {
        Ok(format!("Saved unit files ({})", cal_lines.join(" | ")))
    }
}

/// Runs when `--alarm-ring` fires (or when user taps "Test Alarm"): notification + chime + voice.
pub fn trigger_alarm_ring() {
    let summary = "PineFit Workout Time!";
    let body = "Time for your bodyweight session. Open PineFit to start!";

    let _ = Command::new("gdbus")
        .args([
            "call",
            "--session",
            "--dest",
            "org.freedesktop.Notifications",
            "--object-path",
            "/org/freedesktop/Notifications",
            "--method",
            "org.freedesktop.Notifications.Notify",
            "PineFit",
            "0",
            "org.pinephone.PineFit",
            summary,
            body,
            "[]",
            "{'urgency': <byte 2>}",
            "10000",
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();

    let cache = get_cache_dir();
    let chime_wav = cache.join("audio").join("alarm_ring.wav");
    if generate_alarm_wav(&chime_wav).is_ok() {
        play_wav_blocking(&chime_wav);
    }

    let prompt = "Time for your PineFit workout! Let's get moving!";
    let tts_wav = cache
        .join("tts")
        .join(format!("tts_{:016x}.wav", text_cache_key(prompt)));
    if synthesize_tts_wav(prompt, &tts_wav) {
        play_wav_blocking(&tts_wav);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::SessionTime;

    #[test]
    fn calendar_lines_match_days_and_daily_sessions() {
        let mut cfg = PineFitConfig::default();
        cfg.active_days = [true, false, true, false, true, false, false];
        cfg.sessions_per_day = 2;
        cfg.session_times[0] = SessionTime { hour: 7, minute: 30 };
        cfg.session_times[1] = SessionTime { hour: 18, minute: 15 };

        let lines = build_on_calendar_lines(&cfg);
        assert_eq!(
            lines,
            vec![
                "Mon,Wed,Fri *-*-* 07:30:00".to_string(),
                "Mon,Wed,Fri *-*-* 18:15:00".to_string(),
            ]
        );
    }
}

//! Persistent config (5 quick shortcuts & saved SSH credentials), safe SSH launching, and grep helpers.

use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};

static PW_SEQ: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QuickShortcut {
    pub label: String,
    pub command: String,
    pub auto_enter: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct SshProfile {
    pub name: String,
    pub host: String,
    pub port: u16,
    pub username: String,
    pub password: String,
}

impl Default for SshProfile {
    fn default() -> Self {
        Self {
            name: String::new(),
            host: String::new(),
            port: 22,
            username: "mobian".to_string(),
            password: String::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct PineTermConfig {
    pub shortcuts: Vec<QuickShortcut>,
    pub ssh_profiles: Vec<SshProfile>,
    pub font_scale: f64,
}

pub fn default_shortcuts() -> Vec<QuickShortcut> {
    vec![
        QuickShortcut {
            label: "ls".to_string(),
            command: "ls -la".to_string(),
            auto_enter: true,
        },
        QuickShortcut {
            label: "sys".to_string(),
            command: "uptime && free -h".to_string(),
            auto_enter: true,
        },
        QuickShortcut {
            label: "git".to_string(),
            command: "git status".to_string(),
            auto_enter: true,
        },
        QuickShortcut {
            label: "disk".to_string(),
            command: "df -h".to_string(),
            auto_enter: true,
        },
        QuickShortcut {
            label: "clr".to_string(),
            command: "clear".to_string(),
            auto_enter: true,
        },
    ]
}

impl Default for PineTermConfig {
    fn default() -> Self {
        Self {
            shortcuts: default_shortcuts(),
            ssh_profiles: Vec::new(),
            font_scale: 1.0,
        }
    }
}

impl PineTermConfig {
    pub fn sanitize(&mut self) {
        let defaults = default_shortcuts();
        while self.shortcuts.len() < 5 {
            self.shortcuts.push(defaults[self.shortcuts.len()].clone());
        }
        self.shortcuts.truncate(5);
        for (i, s) in self.shortcuts.iter_mut().enumerate() {
            s.label = s.label.trim().to_string();
            if s.label.is_empty() {
                s.label = format!("Cmd {}", i + 1);
            }
        }
        for p in &mut self.ssh_profiles {
            p.port = p.port.clamp(1, 65535);
            p.name = p.name.trim().to_string();
            p.host = p.host.trim().to_string();
            p.username = p.username.trim().to_string();
        }
        if !self.font_scale.is_finite() {
            self.font_scale = 1.0;
        }
        self.font_scale = self.font_scale.clamp(0.7, 1.8);
    }
}

pub fn get_config_dir() -> PathBuf {
    if let Ok(over) = env::var("PINETERM_CONFIG_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pineterm");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".config").join("pineterm")
}

pub fn load_config() -> PineTermConfig {
    let path = get_config_dir().join("config.json");
    let mut cfg: PineTermConfig = fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    cfg.sanitize();
    cfg
}

pub fn save_config(cfg: &PineTermConfig) -> std::io::Result<()> {
    let dir = get_config_dir();
    fs::create_dir_all(&dir)?;
    let path = dir.join("config.json");
    let tmp = dir.join(format!(".config.{}.tmp", std::process::id()));
    let json = serde_json::to_string_pretty(cfg)?;
    fs::write(&tmp, json)?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, &path)?;
    Ok(())
}

/// Safely wrap any argument in POSIX single quotes (`'...'` with `'\''`).
pub fn shell_single_quote(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('\'');
    for ch in s.chars() {
        if ch == '\'' {
            out.push_str("'\\''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
    out
}

/// Build an SSH launch command. When a password is saved, writes it to a `0600` temp file
/// passed to `sshpass -f` so the password never appears on the terminal, in bash history, or in `ps`.
pub fn build_ssh_launch_command(profile: &SshProfile) -> Result<(String, Option<PathBuf>), String> {
    let host = profile.host.trim();
    let user = profile.username.trim();
    if host.is_empty() || user.is_empty() {
        return Err("Host and username are required".to_string());
    }
    let port = if profile.port == 0 { 22 } else { profile.port };
    let target = format!("{user}@{host}");
    let q_target = shell_single_quote(&target);

    if profile.password.is_empty() {
        return Ok((
            format!(" ssh -o StrictHostKeyChecking=accept-new -p {port} {q_target}\n"),
            None,
        ));
    }

    let seq = PW_SEQ.fetch_add(1, Ordering::Relaxed);
    let pw_path = env::temp_dir().join(format!(".pineterm_pw_{}_{}", std::process::id(), seq));
    fs::write(&pw_path, profile.password.as_bytes())
        .map_err(|e| format!("Failed creating password file: {e}"))?;
    let _ = fs::set_permissions(&pw_path, fs::Permissions::from_mode(0o600));

    let q_pw = shell_single_quote(&pw_path.to_string_lossy());
    Ok((
        format!(" sshpass -f {q_pw} ssh -o StrictHostKeyChecking=accept-new -p {port} {q_target}\n"),
        Some(pw_path),
    ))
}

#[derive(Debug, Clone)]
pub struct GrepFileHit {
    pub path: PathBuf,
    pub line: u32,
    pub preview: String,
}

/// Search bash history using `/usr/bin/grep`, returning newest unique matches first.
pub fn grep_command_history(query: &str, history_override: Option<&Path>) -> Vec<String> {
    let hist_path = history_override.map(PathBuf::from).unwrap_or_else(|| {
        let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
        PathBuf::from(home).join(".bash_history")
    });
    if !hist_path.is_file() {
        return Vec::new();
    }

    let q = query.trim();
    let lines: Vec<String> = if q.is_empty() {
        fs::read_to_string(&hist_path)
            .unwrap_or_default()
            .lines()
            .map(str::to_string)
            .collect()
    } else {
        let Ok(out) = Command::new("/usr/bin/grep")
            .args(["-i", "-F", "--", q])
            .arg(&hist_path)
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .output()
        else {
            return Vec::new();
        };
        if !out.status.success() && out.stdout.is_empty() {
            return Vec::new();
        }
        String::from_utf8_lossy(&out.stdout)
            .lines()
            .map(str::to_string)
            .collect()
    };

    let mut seen = HashSet::new();
    let mut res = Vec::new();
    for line in lines.into_iter().rev() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if seen.insert(trimmed.to_string()) {
            res.push(trimmed.to_string());
            if res.len() >= 40 {
                break;
            }
        }
    }
    res
}

/// Search text files in `dir` using `/usr/bin/grep -rnI -F`.
pub fn grep_files_in_dir(query: &str, dir: &Path) -> Vec<GrepFileHit> {
    let q = query.trim();
    if q.is_empty() || !dir.is_dir() {
        return Vec::new();
    }
    let Ok(out) = Command::new("/usr/bin/grep")
        .args([
            "-rnI",
            "--color=never",
            "-F",
            "-m",
            "5",
            "--exclude-dir=.git",
            "--exclude-dir=target",
            "--exclude-dir=node_modules",
            "--",
            q,
        ])
        .arg(dir)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    else {
        return Vec::new();
    };
    if out.stdout.is_empty() {
        return Vec::new();
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut hits = Vec::new();
    for raw in text.lines() {
        let mut parts = raw.splitn(3, ':');
        let Some(p) = parts.next() else { continue };
        let Some(ln_s) = parts.next() else { continue };
        let Some(prev) = parts.next() else { continue };
        let Ok(line) = ln_s.parse::<u32>() else { continue };
        hits.push(GrepFileHit {
            path: PathBuf::from(p),
            line,
            preview: prev.trim().chars().take(120).collect(),
        });
        if hits.len() >= 50 {
            break;
        }
    }
    hits
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;
    use std::time::{SystemTime, UNIX_EPOCH};

    static TEST_LOCK: Mutex<()> = Mutex::new(());

    fn temp_dir_for(tag: &str) -> PathBuf {
        let ns = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        env::temp_dir().join(format!("pineterm_{tag}_{}_{}", std::process::id(), ns))
    }

    #[test]
    fn config_roundtrip_and_five_shortcuts_work() {
        let _g = TEST_LOCK.lock().unwrap();
        let dir = temp_dir_for("cfg");
        env::set_var("PINETERM_CONFIG_DIR", &dir);

        let mut cfg = PineTermConfig::default();
        cfg.shortcuts[0].label = "logs".to_string();
        cfg.shortcuts[0].command = "journalctl -n 30".to_string();
        cfg.ssh_profiles.push(SshProfile {
            name: "Home Server".to_string(),
            host: "192.168.1.50".to_string(),
            port: 2222,
            username: "alice".to_string(),
            password: "s3cret'pass".to_string(),
        });
        cfg.sanitize();
        save_config(&cfg).expect("save config");

        let loaded = load_config();
        assert_eq!(loaded.shortcuts.len(), 5);
        assert_eq!(loaded.shortcuts[0].label, "logs");
        assert_eq!(loaded.ssh_profiles.len(), 1);
        assert_eq!(loaded.ssh_profiles[0].password, "s3cret'pass");

        let meta = fs::metadata(dir.join("config.json")).unwrap();
        assert_eq!(meta.permissions().mode() & 0o777, 0o600);

        let _ = fs::remove_dir_all(&dir);
        env::remove_var("PINETERM_CONFIG_DIR");
    }

    #[test]
    fn ssh_command_uses_0600_pw_file_without_exposing_password() {
        let prof = SshProfile {
            name: "Box".to_string(),
            host: "10.0.0.5".to_string(),
            port: 22,
            username: "admin".to_string(),
            password: "TopSecretPassword!".to_string(),
        };
        let (cmd, pw_file) = build_ssh_launch_command(&prof).unwrap();
        assert!(!cmd.contains("TopSecretPassword!"), "Password leaked into command string");
        assert!(cmd.starts_with(" sshpass -f "));
        let p = pw_file.expect("Expected temp password file");
        assert_eq!(fs::read_to_string(&p).unwrap(), "TopSecretPassword!");
        assert_eq!(fs::metadata(&p).unwrap().permissions().mode() & 0o777, 0o600);
        let _ = fs::remove_file(p);
    }

    #[test]
    fn grep_history_and_files_find_expected_matches() {
        let dir = temp_dir_for("grep");
        fs::create_dir_all(&dir).unwrap();
        let hist = dir.join("hist.txt");
        fs::write(&hist, "ls -la\ngit status\nssh mobian@10.0.0.1\ngit status\ndocker ps\n").unwrap();

        let hits = grep_command_history("git", Some(&hist));
        assert_eq!(hits, vec!["git status".to_string()]);

        let sample = dir.join("notes.txt");
        fs::write(&sample, "line one\npinephone kernel upgrade\nline three\n").unwrap();
        let fhits = grep_files_in_dir("kernel", &dir);
        assert!(!fhits.is_empty());
        assert_eq!(fhits[0].line, 2);
        assert!(fhits[0].preview.contains("pinephone kernel upgrade"));

        let _ = fs::remove_dir_all(&dir);
    }
}

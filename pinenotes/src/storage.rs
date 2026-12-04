//! Pure-Rust atomic note storage and write-only daily backups.
//! Backups are intentionally never listed, viewed, or deleted by the UI.

use std::env;
use std::ffi::c_long;
use std::fs;
use std::io;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

#[repr(C)]
struct LibcTm {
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
    fn localtime_r(timep: *const c_long, result: *mut LibcTm) -> *mut LibcTm;
}

fn local_tm_parts() -> (i32, i32, i32, i32, i32, i32) {
    unsafe {
        let mut now: c_long = 0;
        time(&mut now);
        let mut tm = std::mem::zeroed::<LibcTm>();
        if localtime_r(&now, &mut tm).is_null() {
            return (1970, 1, 1, 0, 0, 0);
        }
        (
            tm.tm_year + 1900,
            tm.tm_mon + 1,
            tm.tm_mday,
            tm.tm_hour,
            tm.tm_min,
            tm.tm_sec,
        )
    }
}

pub fn local_date_ymd() -> String {
    let (y, m, d, _, _, _) = local_tm_parts();
    format!("{y:04}-{m:02}-{d:02}")
}

pub fn local_timestamp_hms() -> String {
    let (_, _, _, hh, mm, ss) = local_tm_parts();
    format!("{hh:02}{mm:02}{ss:02}")
}

pub fn get_data_dir() -> PathBuf {
    if let Ok(over) = env::var("PINENOTES_DATA_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinenotes");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".local").join("share").join("pinenotes")
}

pub fn notes_path() -> PathBuf {
    get_data_dir().join("notes.txt")
}

pub fn backups_dir() -> PathBuf {
    get_data_dir().join("backups")
}

fn atomic_write(path: &Path, content: &str) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let fname = path
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| "note".to_string());
    let tmp = path.with_file_name(format!(".{fname}.{}.tmp", std::process::id()));
    fs::write(&tmp, content.as_bytes())?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, path)?;
    Ok(())
}

/// Load previous active notes cleanly on startup.
pub fn load_notes() -> String {
    fs::read_to_string(notes_path()).unwrap_or_default()
}

/// Save active notes atomically, and update today's write-only daily backup when non-empty.
/// Empty notes never overwrite or erase any backup.
pub fn save_notes_and_daily_backup(text: &str) -> io::Result<()> {
    atomic_write(&notes_path(), text)?;
    if !text.trim().is_empty() {
        let daily_path = backups_dir().join(format!("{}.txt", local_date_ymd()));
        atomic_write(&daily_path, text)?;
    }
    Ok(())
}

/// Ensure today's daily backup exists when the app starts or crosses midnight.
pub fn ensure_daily_backup_if_needed(text: &str) -> io::Result<()> {
    if text.trim().is_empty() {
        return Ok(());
    }
    let daily_path = backups_dir().join(format!("{}.txt", local_date_ymd()));
    if !daily_path.exists() {
        atomic_write(&daily_path, text)?;
    }
    Ok(())
}

/// Write/preserve a backup snapshot right before clearing a non-empty page.
pub fn backup_before_clear(previous_text: &str) -> io::Result<()> {
    if previous_text.trim().is_empty() {
        return Ok(());
    }
    let bdir = backups_dir();
    let ymd = local_date_ymd();
    let daily_path = bdir.join(format!("{ymd}.txt"));
    if !daily_path.exists() {
        atomic_write(&daily_path, previous_text)?;
        return Ok(());
    }
    let existing = fs::read_to_string(&daily_path).unwrap_or_default();
    if existing != previous_text {
        let hms = local_timestamp_hms();
        let mut cand = bdir.join(format!("{ymd}_{hms}_preclear.txt"));
        let mut idx = 1usize;
        while cand.exists() {
            cand = bdir.join(format!("{ymd}_{hms}_{idx}_preclear.txt"));
            idx += 1;
        }
        atomic_write(&cand, previous_text)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;
    use std::time::{SystemTime, UNIX_EPOCH};

    // Env var PINENOTES_DATA_DIR is process-global; serialize storage tests cleanly.
    static TEST_LOCK: Mutex<()> = Mutex::new(());

    fn temp_dir_for(tag: &str) -> PathBuf {
        let ns = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        std::env::temp_dir().join(format!("pinenotes_{tag}_{}_{}", std::process::id(), ns))
    }

    #[test]
    fn autosave_and_reload_roundtrip() {
        let _g = TEST_LOCK.lock().unwrap();
        let dir = temp_dir_for("roundtrip");
        env::set_var("PINENOTES_DATA_DIR", &dir);

        assert_eq!(load_notes(), "");
        save_notes_and_daily_backup("Buy oat milk & berries\nCall Alex at 14:00").unwrap();
        assert_eq!(load_notes(), "Buy oat milk & berries\nCall Alex at 14:00");

        let daily = backups_dir().join(format!("{}.txt", local_date_ymd()));
        assert!(daily.exists(), "Daily backup should exist");
        assert_eq!(
            fs::read_to_string(&daily).unwrap(),
            "Buy oat milk & berries\nCall Alex at 14:00"
        );

        let _ = fs::remove_dir_all(&dir);
        env::remove_var("PINENOTES_DATA_DIR");
    }

    #[test]
    fn clearing_preserves_backups_and_never_wipes_them() {
        let _g = TEST_LOCK.lock().unwrap();
        let dir = temp_dir_for("clear_preserve");
        env::set_var("PINENOTES_DATA_DIR", &dir);

        let note = "Important draft line 1";
        save_notes_and_daily_backup(note).unwrap();
        backup_before_clear(note).unwrap();
        save_notes_and_daily_backup("").unwrap();

        assert_eq!(load_notes(), "");
        let daily = backups_dir().join(format!("{}.txt", local_date_ymd()));
        assert!(daily.exists(), "Daily backup must survive clear");
        assert_eq!(fs::read_to_string(&daily).unwrap(), note);

        let _ = fs::remove_dir_all(&dir);
        env::remove_var("PINENOTES_DATA_DIR");
    }

    #[test]
    fn second_clear_same_day_creates_preclear_snapshot() {
        let _g = TEST_LOCK.lock().unwrap();
        let dir = temp_dir_for("preclear");
        env::set_var("PINENOTES_DATA_DIR", &dir);

        let daily = backups_dir().join(format!("{}.txt", local_date_ymd()));
        atomic_write(&daily, "Morning backup snapshot").unwrap();

        backup_before_clear("Afternoon edited note before clearing").unwrap();
        save_notes_and_daily_backup("").unwrap();

        assert_eq!(load_notes(), "");
        assert_eq!(fs::read_to_string(&daily).unwrap(), "Morning backup snapshot");

        let preclear_files: Vec<_> = fs::read_dir(backups_dir())
            .unwrap()
            .filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().contains("_preclear.txt"))
            .collect();
        assert_eq!(preclear_files.len(), 1);
        assert_eq!(
            fs::read_to_string(preclear_files[0].path()).unwrap(),
            "Afternoon edited note before clearing"
        );

        let _ = fs::remove_dir_all(&dir);
        env::remove_var("PINENOTES_DATA_DIR");
    }
}

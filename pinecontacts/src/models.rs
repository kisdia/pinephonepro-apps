//! Data models, encrypted vault persistence, AI-friendly natural search, vCard/CRM export,
//! and automatic daily SD card backup for PineContacts.

use crate::crypto::{decrypt_vault, encrypt_vault};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;

pub const VAULT_DOMAIN_BLACKBOOK: &[u8] = b"blackbook";
pub const VAULT_DOMAIN_PASSWORDS: &[u8] = b"passwords";

#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
pub struct GeoPoint {
    pub lat: f64,
    pub lon: f64,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct CaptureMetadata {
    pub created_at_iso: String,
    pub created_date: String,
    pub created_time_local: String,
    pub time_of_day: String,
    pub day_of_week: String,
    pub gps: Option<GeoPoint>,
    pub location_place: String,
    pub weather_summary: String,
    pub meeting_context: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct MatrixInfo {
    pub matrix_id: String,
    pub device_fingerprint: String,
    pub verified_in_person: bool,
    pub verified_at_iso: String,
    pub verified_gps: Option<GeoPoint>,
    pub sas_code: String,
}

/// Deterministic 3-word + 6-hex in-person Matrix SAS verification code.
pub fn compute_sas_code(my_label: &str, peer_matrix_id: &str, date_bucket: &str) -> String {
    const WORDS: [&str; 16] = [
        "PINE", "CEDAR", "SIGNAL", "BEACON", "FROST", "AMBER", "NORTH", "SPARK", "RIVER",
        "SUMMIT", "HARBOR", "SHADOW", "COMPASS", "LANTERN", "ECHO", "SHIELD",
    ];
    let mut h = Sha256::new();
    h.update(my_label.trim().to_ascii_lowercase().as_bytes());
    h.update(b"|");
    h.update(peer_matrix_id.trim().to_ascii_lowercase().as_bytes());
    h.update(b"|");
    h.update(date_bucket.trim().as_bytes());
    let d = h.finalize();
    let w1 = WORDS[(d[0] & 0x0f) as usize];
    let w2 = WORDS[(d[1] & 0x0f) as usize];
    let w3 = WORDS[(d[2] & 0x0f) as usize];
    format!("{w1}-{w2}-{w3} ({:02X}{:02X}{:02X})", d[3], d[4], d[5])
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Contact {
    pub id: String,
    pub full_name: String,
    pub company: String,
    pub job_title: String,
    pub phone: String,
    pub phone_alt: String,
    pub email: String,
    pub website: String,
    pub address: String,
    pub photo_path: Option<String>,
    /// Base64-encoded thumbnail stored directly inside `blackbook.enc` so private photos stay encrypted.
    pub photo_b64: Option<String>,
    pub notes: String,
    pub whatsapp: String,
    pub wechat_id: String,
    pub linkedin: String,
    pub instagram: String,
    pub matrix: MatrixInfo,
    pub marketing_opt_in: bool,
    pub marketing_consent_date: Option<String>,
    pub crm_tags: Vec<String>,
    pub metadata: CaptureMetadata,
    pub updated_at_iso: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct NormalBook {
    pub contacts: Vec<Contact>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct BlackBookVault {
    pub contacts: Vec<Contact>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PasswordCategory {
    #[default]
    Login,
    Banking,
    Wifi,
    ServerSsh,
    Card,
    SecureNote,
}

impl PasswordCategory {
    pub const ALL: [Self; 6] = [
        Self::Login,
        Self::Banking,
        Self::Wifi,
        Self::ServerSsh,
        Self::Card,
        Self::SecureNote,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::Login => "Login",
            Self::Banking => "Banking",
            Self::Wifi => "Wi-Fi",
            Self::ServerSsh => "Server / SSH",
            Self::Card => "Card",
            Self::SecureNote => "Secure Note",
        }
    }

    pub fn from_index(idx: u32) -> Self {
        Self::ALL.get(idx as usize).copied().unwrap_or(Self::Login)
    }

    pub fn to_index(self) -> u32 {
        Self::ALL.iter().position(|c| *c == self).unwrap_or(0) as u32
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct PasswordEntry {
    pub id: String,
    pub title: String,
    pub category: PasswordCategory,
    pub username: String,
    pub password: String,
    pub url: String,
    pub totp_secret: String,
    pub notes: String,
    pub favorite: bool,
    pub created_at_iso: String,
    pub updated_at_iso: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct PasswordVault {
    pub entries: Vec<PasswordEntry>,
}

pub fn get_data_dir() -> PathBuf {
    if let Ok(over) = env::var("PINECONTACTS_DATA_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinecontacts");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".local").join("share").join("pinecontacts")
}

pub fn photos_dir() -> PathBuf {
    get_data_dir().join("photos")
}

pub fn voice_dir() -> PathBuf {
    get_data_dir().join("voice")
}

pub fn contacts_json_path() -> PathBuf {
    get_data_dir().join("contacts.json")
}

pub fn blackbook_vault_path() -> PathBuf {
    get_data_dir().join("blackbook.enc")
}

pub fn passwords_vault_path() -> PathBuf {
    get_data_dir().join("passwords.enc")
}

fn atomic_write_private(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    fs::write(&tmp, bytes)?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, path)?;
    Ok(())
}

pub fn load_normal_book() -> NormalBook {
    let p = contacts_json_path();
    fs::read_to_string(&p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn save_normal_book(book: &NormalBook) -> std::io::Result<()> {
    let json = serde_json::to_string_pretty(book)?;
    atomic_write_private(&contacts_json_path(), json.as_bytes())
}

pub fn blackbook_exists() -> bool {
    blackbook_vault_path().is_file()
}

pub fn passwords_exists() -> bool {
    passwords_vault_path().is_file()
}

pub fn load_blackbook(password: &str) -> Result<BlackBookVault, String> {
    let p = blackbook_vault_path();
    if !p.is_file() {
        return Ok(BlackBookVault::default());
    }
    let blob = fs::read(&p).map_err(|e| format!("Read failed: {e}"))?;
    let pt = decrypt_vault(password, VAULT_DOMAIN_BLACKBOOK, &blob)?;
    serde_json::from_slice(&pt).map_err(|e| format!("Corrupted vault JSON: {e}"))
}

pub fn save_blackbook(password: &str, vault: &BlackBookVault) -> Result<(), String> {
    let json = serde_json::to_vec(vault).map_err(|e| format!("JSON encode error: {e}"))?;
    let blob = encrypt_vault(password, VAULT_DOMAIN_BLACKBOOK, &json)?;
    atomic_write_private(&blackbook_vault_path(), &blob)
        .map_err(|e| format!("Save failed: {e}"))
}

pub fn load_passwords(password: &str) -> Result<PasswordVault, String> {
    let p = passwords_vault_path();
    if !p.is_file() {
        return Ok(PasswordVault::default());
    }
    let blob = fs::read(&p).map_err(|e| format!("Read failed: {e}"))?;
    let pt = decrypt_vault(password, VAULT_DOMAIN_PASSWORDS, &blob)?;
    serde_json::from_slice(&pt).map_err(|e| format!("Corrupted vault JSON: {e}"))
}

pub fn save_passwords(password: &str, vault: &PasswordVault) -> Result<(), String> {
    let json = serde_json::to_vec(vault).map_err(|e| format!("JSON encode error: {e}"))?;
    let blob = encrypt_vault(password, VAULT_DOMAIN_PASSWORDS, &json)?;
    atomic_write_private(&passwords_vault_path(), &blob)
        .map_err(|e| format!("Save failed: {e}"))
}

pub fn new_id(prefix: &str) -> String {
    let mut rnd = [0u8; 6];
    let _ = getrandom::getrandom(&mut rnd);
    format!(
        "{prefix}_{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        rnd[0], rnd[1], rnd[2], rnd[3], rnd[4], rnd[5]
    )
}

pub fn today_date_string() -> String {
    Command::new("/bin/date")
        .arg("+%Y-%m-%d")
        .output()
        .ok()
        .and_then(|o| {
            if o.status.success() {
                Some(String::from_utf8_lossy(&o.stdout).trim().to_string())
            } else {
                None
            }
        })
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "2026-12-05".to_string())
}

pub fn now_iso_string() -> String {
    Command::new("/bin/date")
        .arg("-Iseconds")
        .output()
        .ok()
        .and_then(|o| {
            if o.status.success() {
                Some(String::from_utf8_lossy(&o.stdout).trim().to_string())
            } else {
                None
            }
        })
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "2026-12-05T00:00:00Z".to_string())
}

fn expand_synonyms(tok: &str) -> &'static [&'static str] {
    match tok {
        "storm" | "stormy" | "thunder" | "thunderstorm" | "lightning" | "tempest" => {
            &["storm", "stormy", "thunder", "thunderstorm", "lightning"]
        }
        "rain" | "rainy" | "raining" | "drizzle" | "shower" | "wet" => {
            &["rain", "rainy", "drizzle", "shower", "wet"]
        }
        "snow" | "snowy" | "snowing" | "blizzard" => &["snow", "snowy", "blizzard"],
        "sun" | "sunny" | "clear" => &["sun", "sunny", "clear"],
        "cloud" | "cloudy" | "overcast" => &["cloud", "cloudy", "overcast"],
        "fog" | "foggy" | "mist" => &["fog", "foggy", "mist"],
        "night" | "midnight" | "tonight" | "late" => &["night", "evening", "midnight"],
        "evening" => &["evening", "night"],
        "morning" | "dawn" | "breakfast" => &["morning", "dawn"],
        "afternoon" | "lunch" => &["afternoon"],
        "marketing" | "crm" | "newsletter" | "promo" => &["marketing", "crm", "newsletter"],
        _ => &[],
    }
}

fn is_stop_word(w: &str) -> bool {
    matches!(
        w,
        "i" | "me"
            | "my"
            | "want"
            | "to"
            | "contact"
            | "call"
            | "message"
            | "find"
            | "show"
            | "search"
            | "the"
            | "a"
            | "an"
            | "guy"
            | "gal"
            | "man"
            | "woman"
            | "person"
            | "someone"
            | "who"
            | "met"
            | "meet"
            | "added"
            | "at"
            | "in"
            | "on"
            | "by"
            | "near"
            | "that"
            | "this"
            | "when"
            | "where"
            | "was"
            | "were"
            | "is"
            | "from"
            | "with"
            | "for"
            | "of"
            | "about"
            | "please"
    )
}

/// Score & rank contacts for natural-language AI queries like
/// `"I want to contact the guy I met at Hilton on that stormy night"`.
/// Returns `(contact_index, score, match_reason_summary)` sorted descending by score.
pub fn search_contacts_natural(contacts: &[Contact], query: &str) -> Vec<(usize, u32, String)> {
    let clean_tokens: Vec<String> = query
        .split(|c: char| !c.is_alphanumeric() && c != '@' && c != '_' && c != '.' && c != '+' && c != ':')
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty() && !is_stop_word(s))
        .collect();

    if clean_tokens.is_empty() {
        return contacts
            .iter()
            .enumerate()
            .map(|(i, _)| (i, 1, String::new()))
            .collect();
    }

    let mut ranked = Vec::new();
    for (idx, c) in contacts.iter().enumerate() {
        let name_l = c.full_name.to_ascii_lowercase();
        let org_l = format!("{} {}", c.company, c.job_title).to_ascii_lowercase();
        let place_l = format!(
            "{} {} {}",
            c.metadata.location_place, c.address, c.metadata.meeting_context
        )
        .to_ascii_lowercase();
        let weather_l = c.metadata.weather_summary.to_ascii_lowercase();
        let time_l = format!(
            "{} {} {} {}",
            c.metadata.time_of_day,
            c.metadata.day_of_week,
            c.metadata.created_date,
            c.metadata.created_time_local
        )
        .to_ascii_lowercase();
        let notes_l = format!(
            "{} {} {} {} {} {} {} {} {} {}",
            c.notes,
            c.phone,
            c.email,
            c.whatsapp,
            c.wechat_id,
            c.linkedin,
            c.instagram,
            c.matrix.matrix_id,
            c.crm_tags.join(" "),
            if c.marketing_opt_in { "marketing crm" } else { "" }
        )
        .to_ascii_lowercase();

        let mut score = 0u32;
        let mut matched_reasons: Vec<String> = Vec::new();
        let mut seen_tok: HashSet<String> = HashSet::new();

        for tok in &clean_tokens {
            if !seen_tok.insert(tok.clone()) {
                continue;
            }
            let syns = expand_synonyms(tok);
            let matches_text = |hay: &str| -> bool {
                if hay.contains(tok.as_str()) {
                    return true;
                }
                syns.iter().any(|s| hay.contains(s))
            };

            let mut hit = false;
            if matches_text(&name_l) {
                score += 45;
                hit = true;
            }
            if matches_text(&place_l) {
                score += 36;
                hit = true;
            }
            if matches_text(&weather_l) {
                score += 30;
                hit = true;
            }
            if matches_text(&time_l) {
                score += 24;
                hit = true;
            }
            if matches_text(&org_l) {
                score += 24;
                hit = true;
            }
            if matches_text(&notes_l) {
                score += 18;
                hit = true;
            }
            if hit && matched_reasons.len() < 4 {
                matched_reasons.push(tok.clone());
            }
        }

        if score > 0 {
            ranked.push((idx, score, matched_reasons.join(" · ")));
        }
    }

    ranked.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    ranked
}

/// Detect whether `/media/sd` is a mounted SD card (or use `PINECONTACTS_SD_DIR` test override).
pub fn mounted_sd_root() -> Option<PathBuf> {
    if let Ok(over) = env::var("PINECONTACTS_SD_DIR") {
        if !over.is_empty() {
            let p = PathBuf::from(over);
            if p.is_dir() {
                return Some(p);
            }
        }
    }
    let mounts = fs::read_to_string("/proc/mounts").ok()?;
    if mounts.lines().any(|l| {
        let mut cols = l.split_whitespace();
        let _dev = cols.next();
        matches!(cols.next(), Some("/media/sd"))
    }) {
        let p = PathBuf::from("/media/sd");
        if p.is_dir() {
            return Some(p);
        }
    }
    None
}

/// Copy `contacts.json`, encrypted `.enc` vaults, and `photos/` to `/media/sd/Backups/PineContacts/YYYY-MM-DD/`.
/// Runs once per calendar day unless `force == true`.
pub fn run_daily_sd_backup(force: bool) -> Result<String, String> {
    let Some(sd_root) = mounted_sd_root() else {
        return Err("SD card not mounted at /media/sd".to_string());
    };
    let date = today_date_string();
    let dest = sd_root.join("Backups").join("PineContacts").join(&date);
    if dest.is_dir() && !force {
        return Ok(format!("SD backup already up to date ({date})"));
    }
    fs::create_dir_all(&dest).map_err(|e| format!("SD mkdir failed: {e}"))?;

    let mut copied = 0usize;
    for p in [
        contacts_json_path(),
        blackbook_vault_path(),
        passwords_vault_path(),
    ] {
        if p.is_file() {
            if let Some(fname) = p.file_name() {
                fs::copy(&p, dest.join(fname)).map_err(|e| format!("SD copy failed: {e}"))?;
                copied += 1;
            }
        }
    }
    let src_photos = photos_dir();
    if src_photos.is_dir() {
        let dest_photos = dest.join("photos");
        fs::create_dir_all(&dest_photos).map_err(|e| format!("SD photos mkdir failed: {e}"))?;
        if let Ok(entries) = fs::read_dir(&src_photos) {
            for ent in entries.flatten() {
                let fp = ent.path();
                if fp.is_file() {
                    if let Some(name) = fp.file_name() {
                        let _ = fs::copy(&fp, dest_photos.join(name));
                    }
                }
            }
        }
    }
    Ok(format!(
        "Backed up {copied} files to {}/Backups/PineContacts/{date}",
        sd_root.display()
    ))
}

/// Export opted-in CRM / business marketing contacts to CSV.
pub fn export_crm_csv(contacts: &[Contact], out_path: &Path) -> Result<usize, String> {
    fn csv_esc(s: &str) -> String {
        let clean = s.replace('"', "\"\"");
        format!("\"{clean}\"")
    }
    let mut rows = String::from(
        "full_name,company,job_title,email,phone,whatsapp,wechat_id,linkedin,instagram,matrix_id,consent_date,crm_tags,location_place,created_date\n",
    );
    let mut count = 0usize;
    for c in contacts.iter().filter(|c| c.marketing_opt_in) {
        let line = format!(
            "{},{},{},{},{},{},{},{},{},{},{},{},{},{}\n",
            csv_esc(&c.full_name),
            csv_esc(&c.company),
            csv_esc(&c.job_title),
            csv_esc(&c.email),
            csv_esc(&c.phone),
            csv_esc(&c.whatsapp),
            csv_esc(&c.wechat_id),
            csv_esc(&c.linkedin),
            csv_esc(&c.instagram),
            csv_esc(&c.matrix.matrix_id),
            csv_esc(c.marketing_consent_date.as_deref().unwrap_or("")),
            csv_esc(&c.crm_tags.join(";")),
            csv_esc(&c.metadata.location_place),
            csv_esc(&c.metadata.created_date),
        );
        rows.push_str(&line);
        count += 1;
    }
    fs::write(out_path, rows).map_err(|e| format!("CSV export failed: {e}"))?;
    Ok(count)
}

/// Parse basic `.vcf` (vCard 3.0 / 4.0) contact cards into PineContacts `Contact` entries.
pub fn parse_vcard_contacts(vcf_text: &str) -> Vec<Contact> {
    let unfolded = vcf_text.replace("\r\n ", "").replace("\r\n\t", "");
    let mut list = Vec::new();
    let mut cur: Option<Contact> = None;

    for raw in unfolded.lines() {
        let line = raw.trim();
        let up = line.to_ascii_uppercase();
        if up == "BEGIN:VCARD" {
            let mut c = Contact::default();
            c.id = new_id("ct");
            c.metadata.created_at_iso = now_iso_string();
            c.metadata.created_date = today_date_string();
            c.updated_at_iso = c.metadata.created_at_iso.clone();
            cur = Some(c);
        } else if up == "END:VCARD" {
            if let Some(c) = cur.take() {
                if !c.full_name.trim().is_empty()
                    || !c.phone.trim().is_empty()
                    || !c.email.trim().is_empty()
                {
                    list.push(c);
                }
            }
        } else if let Some(ref mut c) = cur {
            let Some((k_part, v_part)) = line.split_once(':') else {
                continue;
            };
            let key = k_part.split(';').next().unwrap_or("").to_ascii_uppercase();
            let val = v_part.replace("\\n", "\n").trim().to_string();
            match key.as_str() {
                "FN" => c.full_name = val,
                "ORG" => c.company = val.trim_end_matches(';').to_string(),
                "TITLE" => c.job_title = val,
                "TEL" => {
                    if c.phone.is_empty() {
                        c.phone = val;
                    } else if c.phone_alt.is_empty() {
                        c.phone_alt = val;
                    }
                }
                "EMAIL" => {
                    if c.email.is_empty() {
                        c.email = val;
                    }
                }
                "URL" => {
                    if c.website.is_empty() {
                        c.website = val;
                    }
                }
                "ADR" => c.address = val.replace(';', " ").trim().to_string(),
                "NOTE" => c.notes = val,
                _ => {}
            }
        }
    }
    list
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn natural_language_ai_search_finds_hilton_stormy_night() {
        let c1 = Contact {
            id: "c1".to_string(),
            full_name: "Marcus Vance".to_string(),
            company: "Helios Security".to_string(),
            notes: "Discussed hardware keys over coffee".to_string(),
            metadata: CaptureMetadata {
                created_date: "2026-11-18".to_string(),
                time_of_day: "night".to_string(),
                day_of_week: "Wednesday".to_string(),
                location_place: "Hilton London Metropole, Edgware Road".to_string(),
                weather_summary: "Stormy (Thunderstorm), 11°C".to_string(),
                meeting_context: "Hotel lobby tech meetup".to_string(),
                ..Default::default()
            },
            ..Default::default()
        };
        let c2 = Contact {
            id: "c2".to_string(),
            full_name: "Alice Park".to_string(),
            metadata: CaptureMetadata {
                location_place: "Hyde Park Gate".to_string(),
                weather_summary: "Clear / Sunny, 21°C".to_string(),
                time_of_day: "morning".to_string(),
                ..Default::default()
            },
            ..Default::default()
        };
        let list = vec![c2, c1];
        let hits = search_contacts_natural(
            &list,
            "I want to contact the guy I met at Hilton on that stormy night",
        );
        assert!(!hits.is_empty());
        assert_eq!(hits[0].0, 1, "Marcus Vance at Hilton on stormy night must rank #1");
        assert!(hits[0].2.contains("hilton"));
    }

    #[test]
    fn daily_sd_backup_and_crm_export_work() {
        let base = std::env::temp_dir().join(format!("pinecontacts_test_{}", std::process::id()));
        let data_d = base.join("data");
        let sd_d = base.join("sd");
        fs::create_dir_all(&data_d).unwrap();
        fs::create_dir_all(&sd_d).unwrap();

        env::set_var("PINECONTACTS_DATA_DIR", &data_d);
        env::set_var("PINECONTACTS_SD_DIR", &sd_d);

        let book = NormalBook {
            contacts: vec![Contact {
                id: "c1".to_string(),
                full_name: "Elena Rostova".to_string(),
                email: "elena@example.com".to_string(),
                marketing_opt_in: true,
                marketing_consent_date: Some("2026-12-05".to_string()),
                ..Default::default()
            }],
        };
        save_normal_book(&book).unwrap();
        save_blackbook("MasterPass#1", &BlackBookVault::default()).unwrap();
        save_passwords("MasterPass#1", &PasswordVault::default()).unwrap();

        let msg1 = run_daily_sd_backup(false).expect("initial daily backup");
        assert!(msg1.contains("Backed up 3 files"));
        let msg2 = run_daily_sd_backup(false).expect("idempotent second call");
        assert!(msg2.contains("already up to date"));

        let csv_p = base.join("crm.csv");
        let n = export_crm_csv(&book.contacts, &csv_p).expect("csv export");
        assert_eq!(n, 1);
        assert!(fs::read_to_string(&csv_p).unwrap().contains("Elena Rostova"));

        let _ = fs::remove_dir_all(&base);
        env::remove_var("PINECONTACTS_DATA_DIR");
        env::remove_var("PINECONTACTS_SD_DIR");
    }

    #[test]
    fn vcard_parser_and_matrix_sas_work() {
        let vcf = "BEGIN:VCARD\nFN:Ada Lovelace\nORG:Analytical Engines\nTEL:+447700900123\nEMAIL:ada@example.org\nEND:VCARD\n";
        let parsed = parse_vcard_contacts(vcf);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].full_name, "Ada Lovelace");
        assert_eq!(parsed[0].company, "Analytical Engines");

        let sas1 = compute_sas_code("Me", "@ada:matrix.org", "2026-12-05");
        let sas2 = compute_sas_code("Me", "@ada:matrix.org", "2026-12-05");
        assert_eq!(sas1, sas2);
    }
}

//! Rear camera photo capture, business card OCR + optional Gemini refinement,
//! and voice recording -> structured contact field extraction for PineContacts.

use crate::crypto::base64_encode;
use crate::models::voice_dir;
use serde_json::Value;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

#[derive(Debug, Clone, Default)]
pub struct ParsedContactDraft {
    pub full_name: String,
    pub company: String,
    pub job_title: String,
    pub phone: String,
    pub email: String,
    pub website: String,
    pub whatsapp: String,
    pub wechat_id: String,
    pub linkedin: String,
    pub instagram: String,
    pub matrix_id: String,
    pub marketing_opt_in: bool,
    pub location_place: String,
    pub weather_summary: String,
    pub notes: String,
    pub source_label: String,
}

fn discover_rear_pw_node() -> Option<(String, i64)> {
    let out = Command::new("/usr/bin/pw-dump")
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let arr: Value = serde_json::from_slice(&out.stdout).ok()?;
    let mut rear_candidates: Vec<(u8, String, i64)> = Vec::new();
    let mut fallback: Option<(String, i64)> = None;
    for obj in arr.as_array()? {
        if obj.get("type").and_then(|x| x.as_str()) != Some("PipeWire:Interface:Node") {
            continue;
        }
        let Some(props) = obj.pointer("/info/props") else {
            continue;
        };
        if props.get("media.class").and_then(|x| x.as_str()) != Some("Video/Source") {
            continue;
        }
        let name = props
            .get("node.name")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string();
        if name.is_empty() {
            continue;
        }
        let desc = props
            .get("node.description")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let sensor = props
            .get("device.product.name")
            .or_else(|| props.get("node.nick"))
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let loc = props
            .get("api.libcamera.location")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let rotation = props
            .get("api.libcamera.rotation")
            .and_then(|x| x.as_i64())
            .unwrap_or(270);
        if loc == "back" || desc.contains("imx258") || name.to_ascii_lowercase().contains("imx258") {
            let prio = if sensor.contains("imx376") || sensor.contains("imx258") { 0 } else { 1 };
            rear_candidates.push((prio, name, rotation));
        } else if fallback.is_none() {
            fallback = Some((name, rotation));
        }
    }
    rear_candidates.sort_by_key(|c| c.0);
    rear_candidates
        .into_iter()
        .next()
        .map(|(_, n, r)| (n, r))
        .or(fallback)
}

/// Capture a single JPEG frame from the PipeWire rear camera (`gst-launch-1.0`).
pub fn capture_camera_photo(out_path: &Path) -> Result<(), String> {
    if let Some(parent) = out_path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Photo dir error: {e}"))?;
    }
    let Some((node, rotation)) = discover_rear_pw_node() else {
        return Err("No PipeWire camera detected".to_string());
    };
    let flip = if rotation == 90 { "rotate-180" } else { "none" };
    let src_caps = if node.contains("cci_ac4a000") {
        "video/x-raw,format=RGBA,width=[1264,1280],height=[712,720]"
    } else {
        "video/x-raw,width=1280,height=720"
    };
    let pipe = format!(
        "pipewiresrc target-object=\"{node}\" num-buffers=12 ! {src_caps} ! videoconvert ! videoflip method={flip} ! jpegenc quality=88 ! multifilesink location=\"{}\" max-files=1",
        out_path.display()
    );
    let status = Command::new("/usr/bin/gst-launch-1.0")
        .args(["-q", "-e"])
        .args(shell_split_pipeline(&pipe))
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("Camera capture launch failed: {e}"))?;
    if status.success() && out_path.is_file() {
        Ok(())
    } else {
        Err("Camera capture did not produce an image frame".to_string())
    }
}

fn shell_split_pipeline(s: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut in_q = false;
    for ch in s.chars() {
        if ch == '"' {
            in_q = !in_q;
        } else if ch.is_whitespace() && !in_q {
            if !cur.is_empty() {
                out.push(std::mem::take(&mut cur));
            }
        } else {
            cur.push(ch);
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn load_pineide_gemini_key() -> Option<(String, String)> {
    if env::var("PINECONTACTS_OFFLINE_TEST").is_ok_and(|v| v == "1") {
        return None;
    }
    let home = env::var("HOME").ok()?;
    let cfg_path = PathBuf::from(home).join(".config").join("pineide").join("config.json");
    let raw = fs::read_to_string(cfg_path).ok()?;
    let v: Value = serde_json::from_str(&raw).ok()?;
    let key = v.get("api_key").and_then(|x| x.as_str())?.trim().to_string();
    if key.is_empty() {
        return None;
    }
    let model = v
        .get("model")
        .and_then(|x| x.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "gemini-2.5-flash".to_string());
    Some((key, model))
}

fn call_gemini_multimodal_extract(mime: &str, bytes: &[u8], instruction: &str) -> Option<ParsedContactDraft> {
    let (key, model) = load_pineide_gemini_key()?;
    let b64 = base64_encode(bytes);
    let url = format!(
        "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    );
    let body = serde_json::json!({
        "contents": [{
            "parts": [
                { "inline_data": { "mime_type": mime, "data": b64 } },
                { "text": instruction }
            ]
        }]
    });
    let tmp = env::temp_dir().join(format!("pc_gemini_{}.json", std::process::id()));
    fs::write(&tmp, serde_json::to_vec(&body).ok()?).ok()?;
    let out = Command::new("/usr/bin/curl")
        .args([
            "-fsSL",
            "--max-time",
            "18",
            "-H",
            "Content-Type: application/json",
            "-d",
            &format!("@{}", tmp.display()),
            &url,
        ])
        .stderr(Stdio::null())
        .output();
    let _ = fs::remove_file(&tmp);
    let out = out.ok()?;
    if !out.status.success() {
        return None;
    }
    let resp: Value = serde_json::from_slice(&out.stdout).ok()?;
    let txt = resp.pointer("/candidates/0/content/parts/0/text")?.as_str()?;
    let json_start = txt.find('{')?;
    let json_end = txt.rfind('}')?;
    let parsed: Value = serde_json::from_str(&txt[json_start..=json_end]).ok()?;
    Some(ParsedContactDraft {
        full_name: parsed.get("full_name").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        company: parsed.get("company").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        job_title: parsed.get("job_title").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        phone: parsed.get("phone").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        email: parsed.get("email").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        website: parsed.get("website").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        whatsapp: parsed.get("whatsapp").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        wechat_id: parsed.get("wechat_id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        linkedin: parsed.get("linkedin").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        instagram: parsed.get("instagram").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        matrix_id: parsed.get("matrix_id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        marketing_opt_in: parsed.get("marketing_opt_in").and_then(|x| x.as_bool()).unwrap_or(false),
        location_place: parsed.get("location_place").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        weather_summary: parsed.get("weather_summary").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        notes: parsed.get("notes").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        source_label: "Gemini AI".to_string(),
    })
}

fn find_email(s: &str) -> Option<String> {
    for tok in s.split(|c: char| c.is_whitespace() || matches!(c, '<' | '>' | ',' | ';')) {
        let t = tok.trim_matches(|c: char| matches!(c, '.' | ':' | '"' | '\''));
        if t.contains('@') && !t.starts_with('@') {
            if let Some((_, dom)) = t.split_once('@') {
                if dom.contains('.') && dom.len() >= 3 {
                    return Some(t.to_string());
                }
            }
        }
    }
    None
}

fn find_phone(s: &str) -> Option<String> {
    let mut best = String::new();
    let mut cur = String::new();
    for ch in s.chars() {
        if ch.is_ascii_digit() || matches!(ch, '+' | '-' | ' ' | '(' | ')') {
            cur.push(ch);
        } else {
            let digits = cur.chars().filter(|c| c.is_ascii_digit()).count();
            if digits >= 8 && digits <= 15 && cur.trim().len() > best.len() {
                best = cur.trim().to_string();
            }
            cur.clear();
        }
    }
    let digits = cur.chars().filter(|c| c.is_ascii_digit()).count();
    if digits >= 8 && digits <= 15 && cur.trim().len() > best.len() {
        best = cur.trim().to_string();
    }
    if best.is_empty() { None } else { Some(best) }
}

/// Heuristic parser for OCR'd business card text.
pub fn parse_business_card_text(raw: &str) -> ParsedContactDraft {
    let mut d = ParsedContactDraft::default();
    d.source_label = "Tesseract OCR".to_string();
    let mut name_candidates: Vec<String> = Vec::new();
    let mut rest_notes: Vec<String> = Vec::new();

    for line in raw.lines().map(str::trim).filter(|l| !l.is_empty()) {
        let low = line.to_ascii_lowercase();
        if d.email.is_empty() {
            if let Some(em) = find_email(line) {
                d.email = em;
            }
        }
        if low.contains("whatsapp") {
            if let Some(ph) = find_phone(line) {
                d.whatsapp = ph;
                continue;
            }
        }
        if let Some(pos) = low.find("wechat") {
            let tail = line[pos + 6..].trim_start_matches(|c: char| !c.is_ascii_alphanumeric() && c != '_' && c != '-');
            if !tail.is_empty() {
                d.wechat_id = tail.split_whitespace().next().unwrap_or("").to_string();
                continue;
            }
        }
        if let Some(pos) = low.find("linkedin.com/") {
            let tok = line[pos..].split_whitespace().next().unwrap_or("");
            d.linkedin = format!("https://{tok}");
            continue;
        }
        if low.contains("instagram") || low.starts_with("ig:") {
            if let Some(at_pos) = line.find('@') {
                d.instagram = line[at_pos..].split_whitespace().next().unwrap_or("").to_string();
                continue;
            }
        }
        if let Some(at_pos) = line.find('@') {
            let tok = line[at_pos..].split_whitespace().next().unwrap_or("");
            if tok.contains(':') && d.matrix_id.is_empty() {
                d.matrix_id = tok.to_string();
                continue;
            }
        }
        if low.contains("http://") || low.contains("https://") || low.starts_with("www.") {
            if d.website.is_empty() {
                d.website = line.split_whitespace().next().unwrap_or("").to_string();
                continue;
            }
        }
        if d.phone.is_empty() {
            if let Some(ph) = find_phone(line) {
                d.phone = ph;
                continue;
            }
        }
        if d.job_title.is_empty()
            && [
                "ceo", "cto", "founder", "director", "engineer", "manager", "lead", "vp",
                "architect", "consultant", "partner", "developer", "head of",
            ]
            .iter()
            .any(|kw| low.contains(kw))
        {
            d.job_title = line.to_string();
            continue;
        }
        if d.company.is_empty()
            && ["inc", "ltd", "llc", "corp", "gmbh", "labs", "systems", "group", "solutions", "technologies"]
                .iter()
                .any(|kw| low.contains(kw))
        {
            d.company = line.to_string();
            continue;
        }
        if name_candidates.len() < 2
            && !line.contains('@')
            && line.chars().any(|c| c.is_ascii_alphabetic())
            && line.split_whitespace().count() <= 4
        {
            name_candidates.push(line.to_string());
        } else {
            rest_notes.push(line.to_string());
        }
    }

    if let Some(n) = name_candidates.first() {
        d.full_name = n.clone();
    }
    if d.company.is_empty() {
        if let Some(sec) = name_candidates.get(1) {
            d.company = sec.clone();
        }
    }
    if d.whatsapp.is_empty() && !d.phone.is_empty() {
        d.whatsapp = d.phone.clone();
    }
    d.notes = if rest_notes.is_empty() {
        raw.trim().to_string()
    } else {
        rest_notes.join(" | ")
    };
    d
}

/// Run offline Tesseract OCR on `img_path` and optionally refine with Gemini Vision if API key is configured.
pub fn scan_business_card_image(img_path: &Path) -> Result<ParsedContactDraft, String> {
    let tess_out = Command::new("/usr/bin/tesseract")
        .arg(img_path)
        .args(["stdout", "--psm", "6"])
        .stderr(Stdio::null())
        .output();

    let mut draft = match tess_out {
        Ok(o) if o.status.success() => {
            let txt = String::from_utf8_lossy(&o.stdout).to_string();
            parse_business_card_text(&txt)
        }
        _ => ParsedContactDraft::default(),
    };

    if let Ok(bytes) = fs::read(img_path) {
        let prompt = "Extract this business card strictly as JSON with keys: full_name, company, job_title, phone, email, website, whatsapp, wechat_id, linkedin, instagram, matrix_id, notes. Omit missing keys or use empty strings.";
        if let Some(ai) = call_gemini_multimodal_extract("image/jpeg", &bytes, prompt) {
            if draft.full_name.is_empty() { draft.full_name = ai.full_name; }
            if draft.company.is_empty() { draft.company = ai.company; }
            if draft.job_title.is_empty() { draft.job_title = ai.job_title; }
            if draft.phone.is_empty() { draft.phone = ai.phone; }
            if draft.email.is_empty() { draft.email = ai.email; }
            if draft.website.is_empty() { draft.website = ai.website; }
            if draft.whatsapp.is_empty() { draft.whatsapp = ai.whatsapp; }
            if draft.wechat_id.is_empty() { draft.wechat_id = ai.wechat_id; }
            if draft.linkedin.is_empty() { draft.linkedin = ai.linkedin; }
            if draft.instagram.is_empty() { draft.instagram = ai.instagram; }
            if draft.matrix_id.is_empty() { draft.matrix_id = ai.matrix_id; }
            if !ai.notes.is_empty() { draft.notes = ai.notes; }
            draft.source_label = "OCR + Gemini AI".to_string();
        }
    }

    if draft.full_name.is_empty() && draft.email.is_empty() && draft.phone.is_empty() && draft.notes.is_empty() {
        return Err("Could not read text from business card image".to_string());
    }
    Ok(draft)
}

fn extract_clause_until<'a>(tail: &'a str, markers: &[&str]) -> &'a str {
    let seg = tail.split(['.', ',', '\n']).next().unwrap_or("");
    let low = seg.to_ascii_lowercase();
    let mut end = seg.len();
    for m in markers {
        if let Some(idx) = low.find(m) {
            end = end.min(idx);
        }
    }
    seg[..end].trim()
}

/// Extract structured contact fields from a voice transcript or dictated memo.
pub fn parse_voice_transcript(text: &str) -> ParsedContactDraft {
    let mut d = ParsedContactDraft::default();
    d.source_label = "Voice Transcript".to_string();
    d.notes = text.trim().to_string();
    let low = text.to_ascii_lowercase();

    if let Some(em) = find_email(text) {
        d.email = em;
    }
    if let Some(ph) = find_phone(text) {
        d.phone = ph;
    }
    for prefix in ["met ", "name is ", "this is ", "contact "] {
        if let Some(pos) = low.find(prefix) {
            let tail = &text[pos + prefix.len()..];
            let chunk: Vec<&str> = tail
                .split(['.', ',', ';', '\n'])
                .next()
                .unwrap_or("")
                .split_whitespace()
                .collect();
            let take: Vec<&str> = chunk
                .into_iter()
                .take_while(|w| {
                    !matches!(
                        w.to_ascii_lowercase().as_str(),
                        "from" | "at" | "on" | "phone" | "email" | "working" | "who"
                    )
                })
                .take(3)
                .collect();
            if !take.is_empty() {
                d.full_name = take.join(" ");
                break;
            }
        }
    }
    if let Some(pos) = low.find("from ") {
        let comp = extract_clause_until(
            &text[pos + 5..],
            &[" at ", " on ", " phone ", " email ", " whatsapp ", " wechat "],
        );
        if !comp.is_empty() && comp.split_whitespace().count() <= 4 {
            d.company = comp.to_string();
        }
    }
    if let Some(pos) = low.find("at ") {
        let place = extract_clause_until(
            &text[pos + 3..],
            &[" on ", " phone ", " email ", " whatsapp ", " wechat "],
        );
        if !place.is_empty() && place.split_whitespace().count() <= 5 {
            d.location_place = place.to_string();
        }
    }
    if low.contains("marketing") || low.contains("newsletter") || low.contains("crm") || low.contains("opt in") {
        d.marketing_opt_in = !low.contains("do not") && !low.contains("no marketing");
    }
    d
}

pub struct VoiceRecorder {
    child: Option<Child>,
    wav_path: Option<PathBuf>,
}

impl VoiceRecorder {
    pub fn new() -> Self {
        Self {
            child: None,
            wav_path: None,
        }
    }

    pub fn is_recording(&self) -> bool {
        self.child.is_some()
    }

    pub fn start(&mut self) -> Result<PathBuf, String> {
        let dir = voice_dir();
        fs::create_dir_all(&dir).map_err(|e| format!("Voice dir error: {e}"))?;
        let wav = dir.join(format!("memo_{}.wav", crate::models::new_id("v")));
        let pw = Path::new("/usr/bin/pw-record");
        let pa = Path::new("/usr/bin/parecord");
        let child = if pw.is_file() {
            Command::new(pw)
                .args(["--rate=16000", "--channels=1", "--format=s16"])
                .arg(&wav)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .map_err(|e| format!("pw-record failed: {e}"))?
        } else if pa.is_file() {
            Command::new(pa)
                .args(["--file-format=wav", "--rate=16000", "--channels=1"])
                .arg(&wav)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .map_err(|e| format!("parecord failed: {e}"))?
        } else {
            return Err("Neither pw-record nor parecord is installed".to_string());
        };
        self.child = Some(child);
        self.wav_path = Some(wav.clone());
        Ok(wav)
    }

    pub fn stop(&mut self) -> Option<PathBuf> {
        if let Some(mut c) = self.child.take() {
            // Send SIGINT so WAV header is flushed cleanly
            let pid = c.id().to_string();
            let _ = Command::new("/bin/kill").args(["-INT", &pid]).status();
            std::thread::sleep(std::time::Duration::from_millis(250));
            let _ = c.kill();
            let _ = c.wait();
        }
        self.wav_path.take()
    }
}

/// Process a recorded WAV memo via Gemini Audio AI (if configured) or attach saved memo path cleanly.
pub fn transcribe_voice_file(wav_path: &Path) -> ParsedContactDraft {
    if let Ok(bytes) = fs::read(wav_path) {
        if bytes.len() > 256 {
            let prompt = "Transcribe this voice memo describing a new contact and return strictly JSON with keys: full_name, company, job_title, phone, email, website, whatsapp, wechat_id, linkedin, instagram, matrix_id, marketing_opt_in (boolean), location_place, weather_summary, notes.";
            if let Some(mut ai) = call_gemini_multimodal_extract("audio/wav", &bytes, prompt) {
                ai.source_label = "Voice + Gemini AI".to_string();
                return ai;
            }
        }
    }
    ParsedContactDraft {
        notes: format!(
            "Voice memo saved: {} (configure Gemini API key in PineIDE for automatic cloud speech-to-fields, or type key notes here).",
            wav_path.display()
        ),
        source_label: "Voice Memo Saved".to_string(),
        ..Default::default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn business_card_and_voice_parsers_extract_fields() {
        let card = "\
Dr. Elena Novak
VP Engineering
Orbital Mesh Ltd
+44 7700 900456
elena.novak@orbitalmesh.io
https://orbitalmesh.io
linkedin.com/in/elenanovak
WeChat: elena_orb
@elena:matrix.org
";
        let d = parse_business_card_text(card);
        assert_eq!(d.full_name, "Dr. Elena Novak");
        assert_eq!(d.job_title, "VP Engineering");
        assert_eq!(d.company, "Orbital Mesh Ltd");
        assert_eq!(d.email, "elena.novak@orbitalmesh.io");
        assert_eq!(d.phone, "+44 7700 900456");
        assert_eq!(d.wechat_id, "elena_orb");
        assert_eq!(d.matrix_id, "@elena:matrix.org");

        let v = parse_voice_transcript(
            "Met Lucas Sterling from Northstar Labs at Hilton London, phone +44 7700 900888, email lucas@northstar.ai, marketing opt in agreed",
        );
        assert_eq!(v.full_name, "Lucas Sterling");
        assert_eq!(v.company, "Northstar Labs");
        assert_eq!(v.email, "lucas@northstar.ai");
        assert_eq!(v.phone, "+44 7700 900888");
        assert!(v.marketing_opt_in);
    }
}

//! Pure-Rust PCM WAV synthesizer, cached Piper TTS voice coach, and background music controller.

use crate::config::{get_cache_dir, MusicMode};
use std::collections::hash_map::DefaultHasher;
use std::env;
use std::fs;
use std::hash::{Hash, Hasher};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;

const SAMPLE_RATE: u32 = 22_050;
const PIPER_BIN: &str = "/home/mobian/.local/bin/piper";
const PIPER_VOICE: &str = "/home/mobian/.local/share/piper-voices/en_US-ryan-medium.onnx";

fn audio_muted() -> bool {
    env::var("PINEFIT_MUTE_AUDIO").is_ok_and(|v| v == "1")
}

/// Write a mono 16-bit signed PCM WAV file atomically.
pub fn write_wav_mono(path: &Path, samples: &[i16], sample_rate: u32) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let data_bytes = (samples.len() * 2) as u32;
    let riff_size = 36u32.saturating_add(data_bytes);
    let byte_rate = sample_rate * 2;

    let mut buf = Vec::with_capacity(44 + data_bytes as usize);
    buf.extend_from_slice(b"RIFF");
    buf.extend_from_slice(&riff_size.to_le_bytes());
    buf.extend_from_slice(b"WAVE");
    buf.extend_from_slice(b"fmt ");
    buf.extend_from_slice(&16u32.to_le_bytes());
    buf.extend_from_slice(&1u16.to_le_bytes()); // PCM
    buf.extend_from_slice(&1u16.to_le_bytes()); // Mono
    buf.extend_from_slice(&sample_rate.to_le_bytes());
    buf.extend_from_slice(&byte_rate.to_le_bytes());
    buf.extend_from_slice(&2u16.to_le_bytes()); // Block align
    buf.extend_from_slice(&16u16.to_le_bytes()); // Bits/sample
    buf.extend_from_slice(b"data");
    buf.extend_from_slice(&data_bytes.to_le_bytes());
    for &s in samples {
        buf.extend_from_slice(&s.to_le_bytes());
    }

    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    fs::write(&tmp, &buf)?;
    fs::rename(&tmp, path)?;
    Ok(())
}

fn synth_tone(freq_hz: f64, dur_secs: f64, gain: f64) -> Vec<i16> {
    let n = (SAMPLE_RATE as f64 * dur_secs) as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let t = i as f64 / SAMPLE_RATE as f64;
        let env = (t / 0.012).min(1.0) * ((dur_secs - t) / 0.03).clamp(0.0, 1.0);
        let wave = (2.0 * std::f64::consts::PI * freq_hz * t).sin();
        out.push((wave * env * gain * 32000.0) as i16);
    }
    out
}

pub fn generate_beep_wav(path: &Path, high: bool) -> std::io::Result<()> {
    let samples = if high {
        synth_tone(987.77, 0.17, 0.45) // Crisp B5 start/go pip
    } else {
        synth_tone(659.25, 0.11, 0.35) // Soft E5 countdown pip
    };
    write_wav_mono(path, &samples, SAMPLE_RATE)
}

pub fn generate_alarm_wav(path: &Path) -> std::io::Result<()> {
    // Cheerful ascending C5-E5-G5-C6 chime repeated twice
    let notes = [523.25, 659.25, 783.99, 1046.50, 523.25, 659.25, 783.99, 1046.50];
    let mut out = Vec::new();
    for &hz in &notes {
        out.extend_from_slice(&synth_tone(hz, 0.14, 0.42));
        out.extend(std::iter::repeat_n(0i16, (SAMPLE_RATE / 25) as usize));
    }
    write_wav_mono(path, &out, SAMPLE_RATE)
}

/// Synthesize a punchy, bass-heavy 124 BPM loopable workout beat WAV.
pub fn generate_workout_beat_wav(path: &Path) -> std::io::Result<()> {
    let bpm = 124.0;
    let beat_secs = 60.0 / bpm;
    let total_beats = 16usize; // 4 bars of 4/4
    let total_secs = beat_secs * total_beats as f64;
    let n_samples = (SAMPLE_RATE as f64 * total_secs) as usize;
    let mut out = Vec::with_capacity(n_samples);

    // Chord roots (Hz) per 4-beat bar: Am -> F -> C -> G (deep club/fitness bounce)
    let bass_freqs = [110.0, 87.31, 130.81, 98.0];
    let arp_notes = [
        [220.0, 261.63, 329.63, 440.0],
        [174.61, 220.0, 261.63, 349.23],
        [261.63, 329.63, 392.0, 523.25],
        [196.0, 246.94, 293.66, 392.0],
    ];

    let mut lfsr: u32 = 0xACE1_u32;
    for i in 0..n_samples {
        let t = i as f64 / SAMPLE_RATE as f64;
        let beat_pos = t / beat_secs;
        let bar_idx = ((beat_pos / 4.0) as usize) % 4;
        let beat_in_bar = (beat_pos as usize) % 4;
        let in_beat = beat_pos.fract();
        let sub_step = ((beat_pos * 2.0) as usize) % 4;
        let in_eighth = (beat_pos * 2.0).fract();

        // Heavy 808-style kick on every beat (160 -> 46 Hz sweep + fuller sub tail)
        let kick_env = (-in_beat * 7.5).exp();
        let kick_freq = 46.0 + 114.0 * (-in_beat * 22.0).exp();
        let kick_raw = (2.0 * std::f64::consts::PI * kick_freq * (in_beat * beat_secs)).sin();
        let kick = (kick_raw * 1.6).tanh() * kick_env * 0.54;

        // Pseudo-random noise generator for hi-hat & snare snap
        lfsr ^= lfsr << 13;
        lfsr ^= lfsr >> 17;
        lfsr ^= lfsr << 5;
        let noise = ((lfsr & 0xFFFF) as f64 / 32768.0) - 1.0;

        // Crisp off-beat hi-hat on the "&"
        let hat = if in_beat >= 0.5 {
            noise * (-(in_beat - 0.5) * 44.0).exp() * 0.10
        } else {
            0.0
        };

        // Light punchy snare/clap on beats 2 and 4
        let snare = if beat_in_bar == 1 || beat_in_bar == 3 {
            let s_env = (-in_beat * 18.0).exp();
            (noise * 0.65 + (2.0 * std::f64::consts::PI * 195.0 * (in_beat * beat_secs)).sin() * 0.35)
                * s_env
                * 0.18
        } else {
            0.0
        };

        // Layered heavy sub-bass + saturated harmonic mid-bass with downbeat pump
        let bass_f = bass_freqs[bar_idx];
        let sidechain = 0.35 + 0.65 * (in_beat * 3.0).min(1.0);
        let sub_osc = (std::f64::consts::PI * bass_f * t).sin(); // sub octave (-1 oct: 43-65 Hz)
        let mid_osc = ((2.0 * std::f64::consts::PI * bass_f * t).sin()
            + 0.55 * (4.0 * std::f64::consts::PI * bass_f * t).sin()
            + 0.25 * (6.0 * std::f64::consts::PI * bass_f * t).sin())
            * 0.85;
        let sat_mid = (mid_osc * 1.9).tanh();
        let bass_env = (-in_eighth * 3.8).exp() * sidechain;
        let bass = (sub_osc * 0.36 + sat_mid * 0.48) * bass_env;

        // Subtle bright arpeggio accent so melody sits cleanly above heavy bass
        let arp_f = arp_notes[bar_idx][sub_step];
        let arp_env = (1.0 - in_eighth * 0.85).max(0.0) * 0.085;
        let arp_sq = if (2.0 * std::f64::consts::PI * arp_f * t).sin() >= 0.0 {
            0.65
        } else {
            -0.65
        };
        let arp = (0.65 * (2.0 * std::f64::consts::PI * arp_f * t).sin() + 0.35 * arp_sq) * arp_env;

        // Soft limiting so heavy sub + kick never hard-clip
        let mix = ((kick + bass + hat + snare + arp) * 1.12).tanh();
        out.push((mix * 30000.0) as i16);
    }

    write_wav_mono(path, &out, SAMPLE_RATE)
}

pub fn text_cache_key(text: &str) -> u64 {
    let mut h = DefaultHasher::new();
    text.hash(&mut h);
    h.finish()
}

pub fn play_wav_blocking(path: &Path) {
    if audio_muted() || !path.exists() {
        return;
    }
    if Path::new("/usr/bin/pw-play").exists() {
        let _ = Command::new("/usr/bin/pw-play")
            .arg(path)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    } else if Path::new("/usr/bin/paplay").exists() {
        let _ = Command::new("/usr/bin/paplay")
            .arg(path)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

pub fn synthesize_tts_wav(text: &str, out_wav: &Path) -> bool {
    if text.trim().is_empty() {
        return false;
    }
    if out_wav.exists() {
        return true;
    }
    if let Some(parent) = out_wav.parent() {
        let _ = fs::create_dir_all(parent);
    }

    let tmp_wav = out_wav.with_extension(format!("tts.{}.wav", std::process::id()));
    let mut ok = false;

    if Path::new(PIPER_BIN).exists() && Path::new(PIPER_VOICE).exists() {
        if let Ok(mut child) = Command::new(PIPER_BIN)
            .args(["-m", PIPER_VOICE, "-f"])
            .arg(&tmp_wav)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            if let Some(mut stdin) = child.stdin.take() {
                use std::io::Write;
                let _ = stdin.write_all(text.as_bytes());
                let _ = stdin.write_all(b"\n");
            }
            if let Ok(st) = child.wait() {
                ok = st.success() && tmp_wav.exists();
            }
        }
    }

    if !ok && Path::new("/usr/bin/espeak-ng").exists() {
        if let Ok(st) = Command::new("/usr/bin/espeak-ng")
            .args(["-w"])
            .arg(&tmp_wav)
            .arg(text)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
        {
            ok = st.success() && tmp_wav.exists();
        }
    }

    if ok {
        let _ = fs::rename(&tmp_wav, out_wav);
        true
    } else {
        let _ = fs::remove_file(&tmp_wav);
        false
    }
}

enum TtsCmd {
    Prefetch(String),
    Speak(String),
    Beep { high: bool },
    CompleteChime,
    Shutdown,
}

/// Non-blocking background voice + chime coach with disk WAV caching.
pub struct AudioCoach {
    tx: mpsc::Sender<TtsCmd>,
    join_handle: Option<thread::JoinHandle<()>>,
}

impl AudioCoach {
    pub fn spawn() -> Self {
        let (tx, rx) = mpsc::channel::<TtsCmd>();
        let jh = thread::Builder::new()
            .name("pinefit-tts".to_string())
            .spawn(move || tts_worker_loop(rx))
            .expect("spawn pinefit audio worker");
        Self {
            tx,
            join_handle: Some(jh),
        }
    }

    pub fn prefetch(&self, text: &str) {
        if !text.trim().is_empty() {
            let _ = self.tx.send(TtsCmd::Prefetch(text.to_string()));
        }
    }

    pub fn speak(&self, text: &str) {
        if !text.trim().is_empty() {
            let _ = self.tx.send(TtsCmd::Speak(text.to_string()));
        }
    }

    pub fn beep(&self, high: bool) {
        let _ = self.tx.send(TtsCmd::Beep { high });
    }

    pub fn complete_chime(&self) {
        let _ = self.tx.send(TtsCmd::CompleteChime);
    }

    pub fn shutdown(&mut self) {
        let _ = self.tx.send(TtsCmd::Shutdown);
        if let Some(jh) = self.join_handle.take() {
            let _ = jh.join();
        }
    }
}

impl Drop for AudioCoach {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn tts_worker_loop(rx: mpsc::Receiver<TtsCmd>) {
    let cache_dir = get_cache_dir();
    let tts_dir = cache_dir.join("tts");
    let audio_dir = cache_dir.join("audio");
    let _ = fs::create_dir_all(&tts_dir);
    let _ = fs::create_dir_all(&audio_dir);

    let low_beep = audio_dir.join("beep_low.wav");
    let high_beep = audio_dir.join("beep_high.wav");
    let done_chime = audio_dir.join("complete_chime.wav");
    let _ = generate_beep_wav(&low_beep, false);
    let _ = generate_beep_wav(&high_beep, true);
    let _ = generate_alarm_wav(&done_chime);

    while let Ok(cmd) = rx.recv() {
        match cmd {
            TtsCmd::Shutdown => break,
            TtsCmd::Beep { high } => {
                play_wav_blocking(if high { &high_beep } else { &low_beep });
            }
            TtsCmd::CompleteChime => {
                play_wav_blocking(&done_chime);
            }
            TtsCmd::Prefetch(text) => {
                let wav = tts_dir.join(format!("tts_{:016x}.wav", text_cache_key(&text)));
                let _ = synthesize_tts_wav(&text, &wav);
            }
            TtsCmd::Speak(text) => {
                // Coalesce queued Speak commands if user rapidly tapped Skip
                let mut latest = text;
                while let Ok(TtsCmd::Speak(newer)) = rx.try_recv() {
                    latest = newer;
                }
                let wav = tts_dir.join(format!("tts_{:016x}.wav", text_cache_key(&latest)));
                if synthesize_tts_wav(&latest, &wav) {
                    play_wav_blocking(&wav);
                }
            }
        }
    }
}

#[derive(Default)]
struct MusicInner {
    mode: MusicMode,
    folder: PathBuf,
    volume: u8,
    tracks: Vec<PathBuf>,
    track_idx: usize,
    playing: bool,
    child: Option<Child>,
    generation: u64,
}

/// Background music player supporting a built-in looping workout beat, local music folder, or external apps.
pub struct MusicPlayer {
    inner: Arc<Mutex<MusicInner>>,
}

impl MusicPlayer {
    pub fn new(mode: MusicMode, folder: PathBuf, volume: u8) -> Self {
        let mut inner = MusicInner {
            mode,
            folder,
            volume: volume.clamp(5, 100),
            tracks: Vec::new(),
            track_idx: 0,
            playing: false,
            child: None,
            generation: 0,
        };
        inner.tracks = scan_music_folder(&inner.folder);
        Self {
            inner: Arc::new(Mutex::new(inner)),
        }
    }

    pub fn configure(&self, mode: MusicMode, folder: PathBuf, volume: u8) {
        let was_playing = {
            let mut g = self.inner.lock().unwrap();
            let folder_changed = g.folder != folder;
            let mode_changed = g.mode != mode;
            let vol_changed = g.volume != volume.clamp(5, 100);
            g.mode = mode;
            g.volume = volume.clamp(5, 100);
            if folder_changed {
                g.folder = folder;
                g.tracks = scan_music_folder(&g.folder);
                g.track_idx = 0;
            }
            let active = g.playing;
            if active && (mode_changed || folder_changed || vol_changed) {
                g.generation += 1;
                if let Some(mut ch) = g.child.take() {
                    let _ = ch.kill();
                    let _ = ch.wait();
                }
            }
            active && (mode_changed || folder_changed || vol_changed)
        };
        if was_playing {
            self.play();
        }
    }

    pub fn is_playing(&self) -> bool {
        self.inner.lock().unwrap().playing
    }

    pub fn current_label(&self) -> String {
        let g = self.inner.lock().unwrap();
        match g.mode {
            MusicMode::ExternalOnly => "External App Audio (PipeWire Mix)".to_string(),
            MusicMode::BuiltInBeat => {
                if g.playing {
                    "Built-in Synth Beat · 124 BPM (Playing)".to_string()
                } else {
                    "Built-in Synth Beat · 124 BPM".to_string()
                }
            }
            MusicMode::MusicFolder => {
                if g.tracks.is_empty() {
                    format!("No tracks in {} (select folder)", g.folder.display())
                } else {
                    let name = g.tracks[g.track_idx % g.tracks.len()]
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "Track".to_string());
                    format!("{name} ({}/{})", (g.track_idx % g.tracks.len()) + 1, g.tracks.len())
                }
            }
        }
    }

    pub fn play(&self) {
        let (mode, vol, path_opt, gen) = {
            let mut g = self.inner.lock().unwrap();
            if g.mode == MusicMode::ExternalOnly {
                g.playing = false;
                return;
            }
            g.playing = true;
            g.generation += 1;
            if let Some(mut ch) = g.child.take() {
                let _ = ch.kill();
                let _ = ch.wait();
            }
            let track = match g.mode {
                MusicMode::BuiltInBeat => Some(ensure_beat_wav()),
                MusicMode::MusicFolder => {
                    if g.tracks.is_empty() {
                        g.tracks = scan_music_folder(&g.folder);
                    }
                    if g.tracks.is_empty() {
                        None
                    } else {
                        let idx = g.track_idx % g.tracks.len();
                        Some(g.tracks[idx].clone())
                    }
                }
                MusicMode::ExternalOnly => None,
            };
            (g.mode, g.volume, track, g.generation)
        };

        let Some(track_path) = path_opt else {
            return;
        };
        if audio_muted() {
            return;
        }
        spawn_music_child(&self.inner, mode, track_path, vol, gen);
    }

    pub fn stop(&self) {
        let mut g = self.inner.lock().unwrap();
        g.playing = false;
        g.generation += 1;
        if let Some(mut ch) = g.child.take() {
            let _ = ch.kill();
            let _ = ch.wait();
        }
    }

    pub fn next_track(&self) {
        let should_play = {
            let mut g = self.inner.lock().unwrap();
            if !g.tracks.is_empty() {
                g.track_idx = (g.track_idx + 1) % g.tracks.len();
            }
            g.playing
        };
        if should_play {
            self.play();
        }
    }
}

impl Drop for MusicPlayer {
    fn drop(&mut self) {
        self.stop();
    }
}

fn ensure_beat_wav() -> PathBuf {
    let dir = get_cache_dir().join("audio");
    let _ = fs::create_dir_all(&dir);
    let _ = fs::remove_file(dir.join("workout_beat.wav"));
    let p = dir.join("workout_beat_v2.wav");
    if !p.exists() {
        let _ = generate_workout_beat_wav(&p);
    }
    p
}

fn spawn_music_child(
    state: &Arc<Mutex<MusicInner>>,
    mode: MusicMode,
    path: PathBuf,
    volume: u8,
    gen: u64,
) {
    let ffplay = Path::new("/usr/bin/ffplay").exists();
    let child_res = if ffplay {
        let mut cmd = Command::new("/usr/bin/ffplay");
        cmd.args(["-nodisp", "-loglevel", "quiet", "-volume", &volume.to_string()]);
        if mode == MusicMode::BuiltInBeat {
            cmd.args(["-loop", "0"]);
        } else {
            cmd.arg("-autoexit");
        }
        cmd.arg(&path).stdout(Stdio::null()).stderr(Stdio::null()).spawn()
    } else {
        Command::new("/usr/bin/pw-play")
            .arg(&path)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
    };

    if let Ok(child) = child_res {
        let mut g = state.lock().unwrap();
        if g.generation != gen || !g.playing {
            let mut stale = child;
            let _ = stale.kill();
            let _ = stale.wait();
            return;
        }
        g.child = Some(child);

        // Wait in background to advance folder playlist cleanly when a song finishes
        let state_bg = state.clone();
        let _ = thread::Builder::new()
            .name("pinefit-music-watch".to_string())
            .spawn(move || loop {
                thread::sleep(std::time::Duration::from_millis(400));
                let next_to_play = {
                    let mut g = state_bg.lock().unwrap();
                    if g.generation != gen || !g.playing {
                        return;
                    }
                    let finished = match g.child.as_mut() {
                        Some(ch) => ch.try_wait().ok().flatten().is_some(),
                        None => return,
                    };
                    if finished {
                        g.child = None;
                        if g.mode == MusicMode::MusicFolder && !g.tracks.is_empty() {
                            g.track_idx = (g.track_idx + 1) % g.tracks.len();
                            let t = g.tracks[g.track_idx].clone();
                            g.generation += 1;
                            Some((g.mode, t, g.volume, g.generation))
                        } else if g.mode == MusicMode::BuiltInBeat {
                            g.generation += 1;
                            Some((g.mode, ensure_beat_wav(), g.volume, g.generation))
                        } else {
                            None
                        }
                    } else {
                        None
                    }
                };
                if let Some((nm, np, nv, ng)) = next_to_play {
                    spawn_music_child(&state_bg, nm, np, nv, ng);
                    return;
                }
            });
    }
}

pub fn scan_music_folder(dir: &Path) -> Vec<PathBuf> {
    let Ok(entries) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut tracks: Vec<PathBuf> = entries
        .filter_map(|e| e.ok().map(|x| x.path()))
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|ext| ext.to_str())
                    .map(|ext| {
                        matches!(
                            ext.to_ascii_lowercase().as_str(),
                            "mp3" | "ogg" | "opus" | "flac" | "wav" | "m4a" | "aac"
                        )
                    })
                    .unwrap_or(false)
        })
        .collect();
    tracks.sort();
    tracks
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn wav_synthesizers_produce_valid_riff_headers() {
        let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let tmp = std::env::temp_dir().join(format!("pinefit_wav_{}_{}", std::process::id(), ts));
        fs::create_dir_all(&tmp).unwrap();

        let beep = tmp.join("beep.wav");
        let beat = tmp.join("beat.wav");
        generate_beep_wav(&beep, true).unwrap();
        generate_workout_beat_wav(&beat).unwrap();

        let beep_bytes = fs::read(&beep).unwrap();
        assert_eq!(&beep_bytes[0..4], b"RIFF");
        assert_eq!(&beep_bytes[8..12], b"WAVE");
        assert!(beep_bytes.len() > 1000);

        let beat_bytes = fs::read(&beat).unwrap();
        assert_eq!(&beat_bytes[0..4], b"RIFF");
        assert!(beat_bytes.len() > 200_000);

        assert_eq!(text_cache_key("Jumping Jacks"), text_cache_key("Jumping Jacks"));
        assert_ne!(text_cache_key("Jumping Jacks"), text_cache_key("Plank Hold"));

        let _ = fs::remove_dir_all(&tmp);
    }
}

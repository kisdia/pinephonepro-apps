//! Zero-dependency pure-Rust procedural SFX & adaptive sci-fi music synthesizer.
//! Streams stereo s16 PCM via PipeWire (`pw-cat`) with `paplay` / `aplay` fallback.

use std::f32::consts::TAU;
use std::io::Write;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

pub const SAMPLE_RATE: u32 = 24_000;
const BLOCK_FRAMES: usize = 512;
const MAX_SFX_VOICES: usize = 12;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SfxKind {
    TabClick,
    WarpJump,
    ScanPing,
    BuildOutpost,
    CardDeploy,
    AttackHit,
    Overcharge,
    Evolve,
    TradeChime,
    VictoryFanfare,
    DefeatTone,
    ErrorBuzz,
}

impl SfxKind {
    pub const ALL: [SfxKind; 12] = [
        SfxKind::TabClick,
        SfxKind::WarpJump,
        SfxKind::ScanPing,
        SfxKind::BuildOutpost,
        SfxKind::CardDeploy,
        SfxKind::AttackHit,
        SfxKind::Overcharge,
        SfxKind::Evolve,
        SfxKind::TradeChime,
        SfxKind::VictoryFanfare,
        SfxKind::DefeatTone,
        SfxKind::ErrorBuzz,
    ];
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MusicMood {
    Explore,
    Planet,
    Ship,
    Battle,
    Victory,
}

impl MusicMood {
    pub const ALL: [MusicMood; 5] = [
        MusicMood::Explore,
        MusicMood::Planet,
        MusicMood::Ship,
        MusicMood::Battle,
        MusicMood::Victory,
    ];
}

#[derive(Clone, Copy)]
enum Wave {
    Sine,
    Triangle,
    SoftSaw,
    Noise,
}

#[derive(Clone, Copy)]
struct SfxVoice {
    active: bool,
    wave: Wave,
    phase: f32,
    freq_start: f32,
    freq_end: f32,
    elapsed: f32,
    delay: f32,
    attack: f32,
    decay: f32,
    sustain: f32,
    release: f32,
    dur: f32,
    amp: f32,
    pan: f32,
}

impl Default for SfxVoice {
    fn default() -> Self {
        Self {
            active: false,
            wave: Wave::Sine,
            phase: 0.0,
            freq_start: 440.0,
            freq_end: 440.0,
            elapsed: 0.0,
            delay: 0.0,
            attack: 0.005,
            decay: 0.04,
            sustain: 0.3,
            release: 0.05,
            dur: 0.1,
            amp: 0.0,
            pan: 0.0,
        }
    }
}

impl SfxVoice {
    fn osc(wave: Wave, phase: f32, rng_state: &mut u64) -> f32 {
        match wave {
            Wave::Sine => (phase * TAU).sin(),
            Wave::Triangle => 1.0 - 4.0 * (phase.fract() - 0.5).abs(),
            Wave::SoftSaw => {
                let p = phase.fract();
                let saw = 2.0 * p - 1.0;
                0.72 * saw + 0.28 * (phase * TAU).sin()
            }
            Wave::Noise => {
                *rng_state ^= *rng_state << 13;
                *rng_state ^= *rng_state >> 7;
                *rng_state ^= *rng_state << 17;
                let norm = ((*rng_state & 0xffff) as f32) / 32768.0 - 1.0;
                norm
            }
        }
    }

    fn envelope(&self, t: f32) -> f32 {
        if t < 0.0 || t >= self.dur {
            return 0.0;
        }
        let att_end = self.attack;
        let dec_end = att_end + self.decay;
        let rel_start = (self.dur - self.release).max(dec_end);
        if t < att_end && self.attack > 0.0 {
            t / self.attack
        } else if t < dec_end && self.decay > 0.0 {
            let k = (t - att_end) / self.decay;
            1.0 + (self.sustain - 1.0) * k
        } else if t < rel_start {
            self.sustain
        } else {
            let rem = (self.dur - rel_start).max(0.001);
            let k = ((self.dur - t) / rem).clamp(0.0, 1.0);
            self.sustain * k
        }
    }

    fn step(&mut self, dt: f32, rng_state: &mut u64) -> (f32, f32) {
        if !self.active {
            return (0.0, 0.0);
        }
        self.elapsed += dt;
        if self.elapsed < self.delay {
            return (0.0, 0.0);
        }
        let t = self.elapsed - self.delay;
        if t >= self.dur {
            self.active = false;
            return (0.0, 0.0);
        }
        let prog = (t / self.dur.max(0.001)).clamp(0.0, 1.0);
        let freq = self.freq_start + (self.freq_end - self.freq_start) * prog;
        self.phase = (self.phase + freq * dt).fract();
        let env = self.envelope(t) * self.amp;
        let sample = Self::osc(self.wave, self.phase, rng_state) * env;
        let l = sample * ((1.0 - self.pan) * 0.5).sqrt().max(0.25);
        let r = sample * ((1.0 + self.pan) * 0.5).sqrt().max(0.25);
        (l, r)
    }
}

fn midi_to_hz(note: f32) -> f32 {
    440.0 * 2.0_f32.powf((note - 69.0) / 12.0)
}

#[derive(Clone, Copy)]
struct PluckVoice {
    active: bool,
    phase: f32,
    freq: f32,
    elapsed: f32,
    dur: f32,
    amp: f32,
    pan: f32,
    bright: bool,
}

impl Default for PluckVoice {
    fn default() -> Self {
        Self {
            active: false,
            phase: 0.0,
            freq: 220.0,
            elapsed: 0.0,
            dur: 0.3,
            amp: 0.0,
            pan: 0.0,
            bright: false,
        }
    }
}

impl PluckVoice {
    fn step(&mut self, dt: f32) -> (f32, f32) {
        if !self.active {
            return (0.0, 0.0);
        }
        self.elapsed += dt;
        if self.elapsed >= self.dur {
            self.active = false;
            return (0.0, 0.0);
        }
        self.phase = (self.phase + self.freq * dt).fract();
        let k = self.elapsed / self.dur;
        let env = if k < 0.05 { k / 0.05 } else { (1.0 - k).powf(1.6) };
        let tri = 1.0 - 4.0 * (self.phase - 0.5).abs();
        let s = if self.bright {
            0.55 * (self.phase * TAU).sin() + 0.45 * tri + 0.15 * (self.phase * 2.0 * TAU).sin()
        } else {
            0.72 * (self.phase * TAU).sin() + 0.28 * tri
        };
        let out = s * env * self.amp;
        (out * (0.5 - self.pan * 0.35), out * (0.5 + self.pan * 0.35))
    }
}

struct MusicEngine {
    mood: MusicMood,
    seed: u64,
    gain: f32,
    target_gain: f32,
    mood_fade: f32,
    step_idx: u32,
    step_timer: f32,
    pad_phases: [f32; 6],
    bass_phase: f32,
    kick_env: f32,
    kick_phase: f32,
    hat_env: f32,
    snare_env: f32,
    plucks: [PluckVoice; 4],
    rng: u64,
}

impl MusicEngine {
    fn new(mood: MusicMood, seed: u64) -> Self {
        Self {
            mood,
            seed: seed ^ 0x517c_c1b7_2722_0a95,
            gain: 0.42,
            target_gain: 0.42,
            mood_fade: 1.0,
            step_idx: 0,
            step_timer: 0.0,
            pad_phases: [0.0; 6],
            bass_phase: 0.0,
            kick_env: 0.0,
            kick_phase: 0.0,
            hat_env: 0.0,
            snare_env: 0.0,
            plucks: [PluckVoice::default(); 4],
            rng: (seed ^ 0x9e37_79b9_7f4a_7c15).max(1),
        }
    }

    fn set_mood(&mut self, mood: MusicMood, seed: u64) {
        let hashed = seed ^ 0x517c_c1b7_2722_0a95;
        if self.mood != mood || self.seed != hashed {
            self.mood = mood;
            self.seed = hashed;
            self.mood_fade = 0.25;
            self.rng = (hashed ^ 0x6c62_272e_07bb_0142).max(1);
        }
    }

    fn next_u32(&mut self) -> u32 {
        self.rng = self
            .rng
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        (self.rng >> 32) as u32
    }

    fn scale_notes(mood: MusicMood) -> &'static [i32] {
        match mood {
            // D Dorian space ambient
            MusicMood::Explore => &[0, 2, 3, 5, 7, 9, 10, 12],
            // Pentatonic ethereal planet chimes
            MusicMood::Planet => &[0, 3, 5, 7, 10, 12, 15, 17],
            // Warm Sus4/9 engineering tones
            MusicMood::Ship => &[0, 2, 5, 7, 9, 12, 14, 17],
            // Natural minor tactical drive
            MusicMood::Battle => &[0, 2, 3, 5, 7, 8, 10, 12],
            // Bright F Lydian victory motif
            MusicMood::Victory => &[0, 2, 4, 6, 7, 9, 11, 12],
        }
    }

    fn chord_roots(mood: MusicMood) -> [i32; 4] {
        match mood {
            MusicMood::Explore => [50, 48, 45, 47], // Dm - C - Am - Bdim/G
            MusicMood::Planet => [52, 48, 55, 50],  // Em - C - G - D
            MusicMood::Ship => [45, 50, 48, 43],    // Am - Dsus - C - G
            MusicMood::Battle => [45, 41, 48, 43],  // Am - F - C - G
            MusicMood::Victory => [53, 55, 57, 60], // F - G - Am - C
        }
    }

    fn step_duration(&self) -> f32 {
        match self.mood {
            MusicMood::Explore => 0.34,
            MusicMood::Planet => 0.38,
            MusicMood::Ship => 0.30,
            MusicMood::Battle => 60.0 / 126.0 / 4.0, // 16th note @ 126 BPM (~0.119s)
            MusicMood::Victory => 0.20,
        }
    }

    fn spawn_pluck(&mut self, freq: f32, dur: f32, amp: f32, pan: f32, bright: bool) {
        let slot = self
            .plucks
            .iter()
            .position(|p| !p.active)
            .unwrap_or(0);
        self.plucks[slot] = PluckVoice {
            active: true,
            phase: 0.0,
            freq,
            elapsed: 0.0,
            dur,
            amp,
            pan,
            bright,
        };
    }

    fn trigger_step(&mut self) {
        let bar_idx = ((self.step_idx / 16) % 4) as usize;
        let sub = self.step_idx % 16;
        let root = Self::chord_roots(self.mood)[bar_idx];
        let scale = Self::scale_notes(self.mood);

        let pattern_hash = ((self.seed >> ((bar_idx * 8) & 24)) as usize) ^ (sub as usize);
        match self.mood {
            MusicMood::Battle => {
                if sub % 4 == 0 {
                    self.kick_env = 1.0;
                    self.kick_phase = 0.0;
                }
                if sub == 4 || sub == 12 {
                    self.snare_env = 1.0;
                }
                if sub % 2 == 1 {
                    self.hat_env = 0.8;
                }
                if sub % 2 == 0 {
                    let deg = scale[(pattern_hash + sub as usize) % 6];
                    let oct = if sub % 8 == 0 { 24 } else { 12 };
                    let hz = midi_to_hz((root + deg + oct) as f32);
                    let pan = if sub % 4 == 0 { -0.4 } else { 0.4 };
                    self.spawn_pluck(hz, 0.19, 0.14, pan, true);
                }
            }
            MusicMood::Victory => {
                if sub % 2 == 0 {
                    let ornament = (self.next_u32() as usize) % 3;
                    let deg = scale[((sub as usize / 2) + (bar_idx * 2) + ornament) % scale.len()];
                    let hz = midi_to_hz((root + deg + 12) as f32);
                    self.spawn_pluck(hz, 0.34, 0.14, ((sub as f32) / 16.0) - 0.5, true);
                }
            }
            MusicMood::Explore | MusicMood::Planet | MusicMood::Ship => {
                if sub % 4 == 0 || (pattern_hash % 5 == 0 && sub % 2 == 0) {
                    let r = (self.next_u32() as usize) % scale.len();
                    let deg = scale[r];
                    let hz = midi_to_hz((root + deg + 12) as f32);
                    let pan = ((self.next_u32() % 100) as f32 / 50.0) - 1.0;
                    self.spawn_pluck(hz, 0.45, 0.11, pan * 0.65, self.mood == MusicMood::Ship);
                }
            }
        }
        self.step_idx = self.step_idx.wrapping_add(1);
    }

    fn step(&mut self, dt: f32, music_enabled: bool) -> (f32, f32) {
        self.target_gain = if music_enabled { 0.34 } else { 0.0 };
        self.gain += (self.target_gain - self.gain) * (dt * 8.0).min(1.0);
        self.mood_fade = (self.mood_fade + dt * 1.4).min(1.0);

        self.step_timer += dt;
        let step_dur = self.step_duration();
        if self.step_timer >= step_dur {
            self.step_timer -= step_dur;
            if music_enabled {
                self.trigger_step();
            }
        }

        if self.gain < 0.0005 {
            return (0.0, 0.0);
        }

        let bar_idx = ((self.step_idx.wrapping_sub(1) / 16) % 4) as usize;
        let root = Self::chord_roots(self.mood)[bar_idx] as f32;
        let chord_offsets = match self.mood {
            MusicMood::Victory => [0.0, 4.0, 7.0],
            MusicMood::Ship => [0.0, 5.0, 7.0],
            _ => [0.0, 3.0, 7.0],
        };

        // 3 chord voices x 2 detuned oscillators
        let mut pad_l = 0.0_f32;
        let mut pad_r = 0.0_f32;
        for (ci, &off) in chord_offsets.iter().enumerate() {
            let base_hz = midi_to_hz(root + 12.0 + off);
            let i0 = ci * 2;
            let i1 = ci * 2 + 1;
            self.pad_phases[i0] = (self.pad_phases[i0] + base_hz * 0.9965 * dt).fract();
            self.pad_phases[i1] = (self.pad_phases[i1] + base_hz * 1.0035 * dt).fract();
            let o0 = (self.pad_phases[i0] * TAU).sin();
            let o1 = (self.pad_phases[i1] * TAU).sin();
            pad_l += (o0 * 0.7 + o1 * 0.3) * 0.10;
            pad_r += (o0 * 0.3 + o1 * 0.7) * 0.10;
        }

        // Sub-bass anchor (pulsed in Battle)
        let bass_hz = midi_to_hz(root - 12.0);
        self.bass_phase = (self.bass_phase + bass_hz * dt).fract();
        let bass_raw = 0.78 * (self.bass_phase * TAU).sin() + 0.22 * (1.0 - 4.0 * (self.bass_phase - 0.5).abs());
        let bass_amp = if self.mood == MusicMood::Battle { 0.20 } else { 0.14 };
        let mut mix_l = pad_l + bass_raw * bass_amp;
        let mut mix_r = pad_r + bass_raw * bass_amp;

        // Arpeggio / melody plucks
        for pluck in &mut self.plucks {
            let (pl, pr) = pluck.step(dt);
            mix_l += pl;
            mix_r += pr;
        }

        // Battle percussion
        if self.kick_env > 0.001 {
            let kf = 46.0 + 115.0 * self.kick_env;
            self.kick_phase = (self.kick_phase + kf * dt).fract();
            let ks = (self.kick_phase * TAU).sin() * self.kick_env * 0.32;
            self.kick_env *= (-dt * 19.0).exp();
            mix_l += ks;
            mix_r += ks;
        }
        if self.snare_env > 0.001 {
            let n = ((self.next_u32() & 0xffff) as f32 / 32768.0) - 1.0;
            let sn = n * self.snare_env * 0.16;
            self.snare_env *= (-dt * 24.0).exp();
            mix_l += sn;
            mix_r += sn;
        }
        if self.hat_env > 0.001 {
            let n = ((self.next_u32() & 0xffff) as f32 / 32768.0) - 1.0;
            let h = n * self.hat_env * 0.07;
            self.hat_env *= (-dt * 45.0).exp();
            mix_l += h * 0.8;
            mix_r += h * 1.1;
        }

        let g = self.gain * self.mood_fade;
        (mix_l * g, mix_r * g)
    }
}

/// Pure-Rust real-time stereo PCM mixer combining procedural music and polyphonic SFX.
pub struct AudioMixer {
    voices: [SfxVoice; MAX_SFX_VOICES],
    music: MusicEngine,
    pub music_enabled: bool,
    rng_state: u64,
    lp_l: f32,
    lp_r: f32,
}

impl AudioMixer {
    pub fn new(music_enabled: bool) -> Self {
        Self {
            voices: [SfxVoice::default(); MAX_SFX_VOICES],
            music: MusicEngine::new(MusicMood::Explore, 1),
            music_enabled,
            rng_state: 0x9e37_79b9_7f4a_7c15,
            lp_l: 0.0,
            lp_r: 0.0,
        }
    }

    pub fn set_mood(&mut self, mood: MusicMood, seed: u64) {
        self.music.set_mood(mood, seed);
    }

    fn alloc_voice(&mut self, voice: SfxVoice) {
        let slot = self
            .voices
            .iter()
            .position(|v| !v.active)
            .unwrap_or_else(|| {
                self.voices
                    .iter()
                    .enumerate()
                    .max_by(|a, b| a.1.elapsed.partial_cmp(&b.1.elapsed).unwrap_or(std::cmp::Ordering::Equal))
                    .map(|(i, _)| i)
                    .unwrap_or(0)
            });
        self.voices[slot] = voice;
    }

    pub fn trigger_sfx(&mut self, kind: SfxKind) {
        match kind {
            SfxKind::TabClick => self.alloc_voice(SfxVoice {
                active: true,
                wave: Wave::Sine,
                freq_start: 780.0,
                freq_end: 540.0,
                attack: 0.002,
                decay: 0.025,
                sustain: 0.2,
                release: 0.02,
                dur: 0.055,
                amp: 0.24,
                ..Default::default()
            }),
            SfxKind::WarpJump => {
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::SoftSaw,
                    freq_start: 140.0,
                    freq_end: 820.0,
                    attack: 0.03,
                    decay: 0.14,
                    sustain: 0.5,
                    release: 0.16,
                    dur: 0.42,
                    amp: 0.30,
                    pan: -0.25,
                    ..Default::default()
                });
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::Sine,
                    freq_start: 280.0,
                    freq_end: 1240.0,
                    delay: 0.04,
                    attack: 0.02,
                    decay: 0.10,
                    sustain: 0.4,
                    release: 0.18,
                    dur: 0.38,
                    amp: 0.24,
                    pan: 0.25,
                    ..Default::default()
                });
            }
            SfxKind::ScanPing => {
                for (i, freq) in [960.0_f32, 1440.0].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::Sine,
                        freq_start: freq,
                        freq_end: freq * 1.03,
                        delay: i as f32 * 0.075,
                        attack: 0.004,
                        decay: 0.08,
                        sustain: 0.25,
                        release: 0.10,
                        dur: 0.22,
                        amp: 0.24,
                        pan: if i == 0 { -0.2 } else { 0.2 },
                        ..Default::default()
                    });
                }
            }
            SfxKind::BuildOutpost => {
                for (i, freq) in [240.0_f32, 360.0, 540.0].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::Triangle,
                        freq_start: freq,
                        freq_end: freq * 1.02,
                        delay: i as f32 * 0.055,
                        attack: 0.005,
                        decay: 0.05,
                        sustain: 0.4,
                        release: 0.08,
                        dur: 0.16,
                        amp: 0.28,
                        ..Default::default()
                    });
                }
            }
            SfxKind::CardDeploy => {
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::Triangle,
                    freq_start: 190.0,
                    freq_end: 95.0,
                    attack: 0.003,
                    decay: 0.05,
                    sustain: 0.2,
                    release: 0.04,
                    dur: 0.11,
                    amp: 0.34,
                    ..Default::default()
                });
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::Sine,
                    freq_start: 620.0,
                    freq_end: 880.0,
                    delay: 0.02,
                    attack: 0.004,
                    decay: 0.06,
                    sustain: 0.3,
                    release: 0.06,
                    dur: 0.14,
                    amp: 0.22,
                    ..Default::default()
                });
            }
            SfxKind::AttackHit => {
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::Noise,
                    freq_start: 500.0,
                    freq_end: 180.0,
                    attack: 0.001,
                    decay: 0.05,
                    sustain: 0.15,
                    release: 0.05,
                    dur: 0.12,
                    amp: 0.34,
                    ..Default::default()
                });
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::SoftSaw,
                    freq_start: 260.0,
                    freq_end: 72.0,
                    attack: 0.002,
                    decay: 0.07,
                    sustain: 0.2,
                    release: 0.05,
                    dur: 0.15,
                    amp: 0.36,
                    ..Default::default()
                });
            }
            SfxKind::Overcharge => {
                self.alloc_voice(SfxVoice {
                    active: true,
                    wave: Wave::SoftSaw,
                    freq_start: 330.0,
                    freq_end: 990.0,
                    attack: 0.01,
                    decay: 0.12,
                    sustain: 0.45,
                    release: 0.12,
                    dur: 0.30,
                    amp: 0.28,
                    ..Default::default()
                });
            }
            SfxKind::Evolve => {
                for (i, freq) in [440.0_f32, 554.37, 659.25, 880.0].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::Sine,
                        freq_start: freq,
                        freq_end: freq * 1.05,
                        delay: i as f32 * 0.06,
                        attack: 0.008,
                        decay: 0.08,
                        sustain: 0.45,
                        release: 0.14,
                        dur: 0.28,
                        amp: 0.24,
                        pan: (i as f32 - 1.5) * 0.2,
                        ..Default::default()
                    });
                }
            }
            SfxKind::TradeChime => {
                for (i, freq) in [880.0_f32, 1318.5].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::Sine,
                        freq_start: freq,
                        freq_end: freq,
                        delay: i as f32 * 0.05,
                        attack: 0.003,
                        decay: 0.06,
                        sustain: 0.3,
                        release: 0.09,
                        dur: 0.18,
                        amp: 0.24,
                        ..Default::default()
                    });
                }
            }
            SfxKind::VictoryFanfare => {
                for (i, freq) in [523.25_f32, 659.25, 783.99, 1046.5].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::Triangle,
                        freq_start: freq,
                        freq_end: freq,
                        delay: i as f32 * 0.09,
                        attack: 0.01,
                        decay: 0.08,
                        sustain: 0.6,
                        release: 0.20,
                        dur: if i == 3 { 0.48 } else { 0.22 },
                        amp: 0.28,
                        pan: (i as f32 - 1.5) * 0.18,
                        ..Default::default()
                    });
                }
            }
            SfxKind::DefeatTone => {
                for (i, freq) in [329.63_f32, 261.63, 196.0].into_iter().enumerate() {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::SoftSaw,
                        freq_start: freq,
                        freq_end: freq * 0.94,
                        delay: i as f32 * 0.12,
                        attack: 0.01,
                        decay: 0.10,
                        sustain: 0.5,
                        release: 0.16,
                        dur: 0.30,
                        amp: 0.26,
                        ..Default::default()
                    });
                }
            }
            SfxKind::ErrorBuzz => {
                for i in 0..2 {
                    self.alloc_voice(SfxVoice {
                        active: true,
                        wave: Wave::SoftSaw,
                        freq_start: 165.0,
                        freq_end: 130.0,
                        delay: i as f32 * 0.08,
                        attack: 0.002,
                        decay: 0.03,
                        sustain: 0.6,
                        release: 0.02,
                        dur: 0.07,
                        amp: 0.28,
                        ..Default::default()
                    });
                }
            }
        }
    }

    /// Render `out.len() / 2` stereo `i16` frames.
    pub fn render_block(&mut self, out: &mut [i16]) {
        let dt = 1.0_f32 / (SAMPLE_RATE as f32);
        let lp_alpha = 0.72_f32;
        for frame in out.chunks_exact_mut(2) {
            let (ml, mr) = self.music.step(dt, self.music_enabled);
            let mut sl = ml;
            let mut sr = mr;
            for v in &mut self.voices {
                if v.active {
                    let (vl, vr) = v.step(dt, &mut self.rng_state);
                    sl += vl;
                    sr += vr;
                }
            }
            self.lp_l += (sl - self.lp_l) * lp_alpha;
            self.lp_r += (sr - self.lp_r) * lp_alpha;
            let cl = (self.lp_l * 1.15).tanh();
            let cr = (self.lp_r * 1.15).tanh();
            frame[0] = (cl * 31_000.0).clamp(-32_767.0, 32_767.0) as i16;
            frame[1] = (cr * 31_000.0).clamp(-32_767.0, 32_767.0) as i16;
        }
    }
}

enum AudioCmd {
    Play(SfxKind),
    SetMood(MusicMood, u64),
    SetMusic(bool),
    Wake,
    Shutdown,
}

fn spawn_pcm_sink() -> Option<Child> {
    let rate_str = SAMPLE_RATE.to_string();
    let pw = Command::new("pw-cat")
        .args([
            "--playback",
            "--raw",
            "--rate",
            &rate_str,
            "--channels",
            "2",
            "--format",
            "s16",
            "--latency",
            "40ms",
            "--media-role",
            "Game",
            "-",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    if let Ok(child) = pw {
        return Some(child);
    }

    let pa = Command::new("paplay")
        .args([
            "--raw",
            &format!("--rate={rate_str}"),
            "--channels=2",
            "--format=s16le",
            "--client-name=SHARDLINE",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    if let Ok(child) = pa {
        return Some(child);
    }

    let aplay = Command::new("aplay")
        .args(["-q", "-t", "raw", "-f", "S16_LE", "-r", &rate_str, "-c", "2"])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    aplay.ok()
}

fn stop_sink(sink: &mut Option<Child>) {
    if let Some(mut child) = sink.take() {
        drop(child.stdin.take());
        let _ = child.kill();
        let _ = child.wait();
    }
}

/// Non-blocking PipeWire/PulseAudio procedural audio thread controller.
pub struct AudioEngine {
    tx: Option<mpsc::Sender<AudioCmd>>,
    muted: Arc<AtomicBool>,
    music_enabled: Arc<AtomicBool>,
    handle: Mutex<Option<thread::JoinHandle<()>>>,
}

impl AudioEngine {
    /// Start audio playback thread when `enabled` is true; `false` is headless no-op for tests.
    pub fn new(enabled: bool) -> Self {
        let muted = Arc::new(AtomicBool::new(false));
        let music_enabled = Arc::new(AtomicBool::new(true));
        if !enabled {
            return Self {
                tx: None,
                muted,
                music_enabled,
                handle: Mutex::new(None),
            };
        }

        let (tx, rx) = mpsc::channel();
        let muted_c = Arc::clone(&muted);
        let music_c = Arc::clone(&music_enabled);

        let handle = thread::Builder::new()
            .name("shardline-audio".into())
            .spawn(move || {
                audio_worker(rx, muted_c, music_c);
            })
            .ok();

        Self {
            tx: Some(tx),
            muted,
            music_enabled,
            handle: Mutex::new(handle),
        }
    }

    pub fn play(&self, sfx: SfxKind) {
        if self.muted.load(Ordering::Relaxed) {
            return;
        }
        if let Some(tx) = &self.tx {
            let _ = tx.send(AudioCmd::Play(sfx));
        }
    }

    pub fn set_mood(&self, mood: MusicMood, seed: u64) {
        if let Some(tx) = &self.tx {
            let _ = tx.send(AudioCmd::SetMood(mood, seed));
        }
    }

    pub fn is_muted(&self) -> bool {
        self.muted.load(Ordering::Relaxed)
    }

    pub fn toggle_mute(&self) -> bool {
        let next = !self.muted.load(Ordering::Relaxed);
        self.muted.store(next, Ordering::Relaxed);
        if let Some(tx) = &self.tx {
            let _ = tx.send(AudioCmd::Wake);
        }
        next
    }

    pub fn is_music_enabled(&self) -> bool {
        self.music_enabled.load(Ordering::Relaxed)
    }

    pub fn toggle_music(&self) -> bool {
        let next = !self.music_enabled.load(Ordering::Relaxed);
        self.music_enabled.store(next, Ordering::Relaxed);
        if let Some(tx) = &self.tx {
            let _ = tx.send(AudioCmd::SetMusic(next));
        }
        next
    }

    pub fn shutdown(&self) {
        if let Some(tx) = &self.tx {
            let _ = tx.send(AudioCmd::Shutdown);
        }
        if let Ok(mut guard) = self.handle.lock() {
            if let Some(h) = guard.take() {
                let _ = h.join();
            }
        }
    }
}

impl Drop for AudioEngine {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn audio_worker(rx: mpsc::Receiver<AudioCmd>, muted: Arc<AtomicBool>, music_enabled: Arc<AtomicBool>) {
    let mut mixer = AudioMixer::new(music_enabled.load(Ordering::Relaxed));
    let mut pcm_i16 = [0_i16; BLOCK_FRAMES * 2];
    let mut pcm_bytes = vec![0_u8; BLOCK_FRAMES * 4];
    let mut sink: Option<Child> = None;
    let block_dur = Duration::from_secs_f64((BLOCK_FRAMES as f64) / (SAMPLE_RATE as f64));
    let mut next_deadline = Instant::now();

    loop {
        if muted.load(Ordering::Relaxed) {
            stop_sink(&mut sink);
            match rx.recv() {
                Ok(AudioCmd::Shutdown) | Err(_) => break,
                Ok(AudioCmd::SetMood(m, s)) => mixer.set_mood(m, s),
                Ok(AudioCmd::SetMusic(en)) => mixer.music_enabled = en,
                Ok(AudioCmd::Play(_)) | Ok(AudioCmd::Wake) => {}
            }
            next_deadline = Instant::now();
            continue;
        }

        while let Ok(cmd) = rx.try_recv() {
            match cmd {
                AudioCmd::Play(sfx) => mixer.trigger_sfx(sfx),
                AudioCmd::SetMood(m, s) => mixer.set_mood(m, s),
                AudioCmd::SetMusic(en) => mixer.music_enabled = en,
                AudioCmd::Wake => {}
                AudioCmd::Shutdown => {
                    stop_sink(&mut sink);
                    return;
                }
            }
        }

        if sink.is_none() {
            sink = spawn_pcm_sink();
            if sink.is_none() {
                // No audio sink binary/daemon available; sleep briefly on rx instead of spinning.
                match rx.recv_timeout(Duration::from_millis(250)) {
                    Ok(AudioCmd::Shutdown) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Ok(AudioCmd::SetMood(m, s)) => mixer.set_mood(m, s),
                    Ok(AudioCmd::SetMusic(en)) => mixer.music_enabled = en,
                    _ => {}
                }
                continue;
            }
            next_deadline = Instant::now();
        }

        mixer.render_block(&mut pcm_i16);
        for (idx, &sample) in pcm_i16.iter().enumerate() {
            let b = sample.to_le_bytes();
            pcm_bytes[idx * 2] = b[0];
            pcm_bytes[idx * 2 + 1] = b[1];
        }

        let write_ok = if let Some(child) = sink.as_mut() {
            if let Some(stdin) = child.stdin.as_mut() {
                stdin.write_all(&pcm_bytes).is_ok()
            } else {
                false
            }
        } else {
            false
        };

        if !write_ok {
            stop_sink(&mut sink);
            thread::sleep(Duration::from_millis(80));
            next_deadline = Instant::now();
            continue;
        }

        next_deadline += block_dur;
        let now = Instant::now();
        if next_deadline > now {
            let sleep_for = (next_deadline - now).min(Duration::from_millis(25));
            thread::sleep(sleep_for);
        } else if now - next_deadline > Duration::from_millis(80) {
            next_deadline = now;
        }
    }

    stop_sink(&mut sink);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_sfx_produces_non_silent_bounded_pcm() {
        for kind in SfxKind::ALL {
            let mut mixer = AudioMixer::new(false);
            mixer.trigger_sfx(kind);
            let mut peak: i32 = 0;
            let mut buf = [0_i16; BLOCK_FRAMES * 2];
            for _ in 0..24 {
                mixer.render_block(&mut buf);
                for &s in &buf {
                    peak = peak.max(s.saturating_abs() as i32);
                }
            }
            assert!(peak > 100, "{kind:?} produced insufficient amplitude: {peak}");
        }
    }

    #[test]
    fn every_music_mood_renders_non_silent_audio() {
        for mood in MusicMood::ALL {
            let mut m1 = AudioMixer::new(true);
            m1.set_mood(mood, 101);
            let mut m2 = AudioMixer::new(true);
            m2.set_mood(mood, 909);

            let mut buf1 = [0_i16; BLOCK_FRAMES * 2];
            let mut buf2 = [0_i16; BLOCK_FRAMES * 2];
            let mut peak1: i32 = 0;
            let mut diff_sum: i64 = 0;
            for _ in 0..32 {
                m1.render_block(&mut buf1);
                m2.render_block(&mut buf2);
                for (a, b) in buf1.iter().zip(buf2.iter()) {
                    peak1 = peak1.max(a.saturating_abs() as i32);
                    diff_sum += (*a as i64 - *b as i64).abs();
                }
            }
            assert!(peak1 > 100, "{mood:?} produced silent audio: {peak1}");
            assert!(diff_sum > 0, "{mood:?} ignored seed differentiation");
        }
    }

    #[test]
    fn muted_or_headless_engine_is_safe() {
        let engine = AudioEngine::new(false);
        assert!(!engine.is_muted());
        assert!(engine.is_music_enabled());
        engine.play(SfxKind::WarpJump);
        engine.set_mood(MusicMood::Battle, 42);
        assert!(engine.toggle_mute());
        assert!(!engine.toggle_music());
        engine.play(SfxKind::VictoryFanfare);
        engine.shutdown();
    }
}

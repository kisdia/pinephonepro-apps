"""Procedural alarm tone synthesizer and PipeWire gentle wake-up ramp engine."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from typing import Callable, List, Optional, Tuple

import numpy as np

SAMPLE_RATE = 22050

# 10 selectable alarm tones: (id, name, description)
ALARM_TONES: List[Tuple[str, str, str]] = [
    ("sunrise_harp", "Sunrise Harp", "Warm ascending pentatonic arpeggio"),
    ("tibetan_bowl", "Tibetan Bowl", "Resonant bronze singing-bowl overtones"),
    ("ocean_chimes", "Ocean Chimes", "Breezy wind-chime sparkle intervals"),
    ("forest_birds", "Forest Dawn", "Organic melodic morning bird chirps"),
    ("crystal_marimba", "Crystal Marimba", "Woody bright marimba rhythm"),
    ("cosmic_pulse", "Cosmic Pulse", "Ambient sci-fi chord swell & pulse"),
    ("classic_bell", "Classic Bell", "Crisp vintage twin-bell alarm ring"),
    ("digital_radar", "Digital Radar", "Clean double-beep sonar wake tone"),
    ("beacon_alert", "Beacon Alert", "Energetic rising siren-chime alert"),
    ("zen_piano", "Zen Piano", "Gentle electric-piano ninth chord"),
]

ALARM_TONE_LABELS = {tid: name for tid, name, _ in ALARM_TONES}


def _env_ad(n: int, attack_frac: float, sharpness: float) -> np.ndarray:
    """Create smooth note envelope morphing from soft swell to crisp strike."""
    t = np.linspace(0.0, 1.0, max(2, n), endpoint=False)
    atk_end = max(0.015, attack_frac * (1.0 - 0.72 * sharpness))
    atk = np.clip(t / atk_end, 0.0, 1.0)
    atk = np.power(atk, 1.5 - 0.8 * sharpness)
    decay_rate = 1.6 + 3.2 * sharpness
    dec = np.exp(-decay_rate * np.maximum(0.0, t - atk_end))
    tail_fade = np.clip((1.0 - t) / 0.08, 0.0, 1.0)
    return atk * dec * tail_fade


def _add_harmonic_note(
    buf: np.ndarray,
    start_s: float,
    dur_s: float,
    freq: float,
    amp: float,
    intensity: float,
    sr: int,
    *,
    partials: Tuple[float, ...] = (1.0, 2.0, 3.0, 4.0, 5.0),
) -> None:
    i0 = max(0, int(start_s * sr))
    n = min(len(buf) - i0, int(dur_s * sr))
    if n <= 4:
        return
    t = np.arange(n, dtype=np.float64) / sr
    env = _env_ad(n, 0.25, intensity)

    # Low intensity -> pure fundamental; high intensity -> progressively richer upper harmonics
    sig = np.zeros(n, dtype=np.float64)
    for k_idx, ratio in enumerate(partials):
        if k_idx == 0:
            w = 1.0
        else:
            cutoff = (k_idx - 1) * 0.20
            if intensity <= cutoff:
                continue
            ramp = min(1.0, (intensity - cutoff) / 0.35)
            w = ramp * (0.55 / (k_idx ** 1.15))
        sig += w * np.sin(2.0 * math_pi() * freq * ratio * t)

    norm = np.max(np.abs(sig)) or 1.0
    buf[i0 : i0 + n] += (amp / norm) * sig * env


def math_pi() -> float:
    return 3.141592653589793


def synthesize_tone_chunk(
    tone_id: str,
    duration_sec: float = 4.0,
    *,
    intensity: float = 1.0,
    volume: float = 0.85,
    sample_rate: int = SAMPLE_RATE,
) -> np.ndarray:
    """Synthesize a floating-point [-1, 1] mono audio chunk with intensity & volume morphing."""
    sr = int(sample_rate)
    n_total = max(128, int(round(duration_sec * sr)))
    buf = np.zeros(n_total, dtype=np.float64)
    inten = max(0.0, min(1.0, float(intensity)))
    vol = max(0.02, min(1.0, float(volume)))

    tid = tone_id if any(t[0] == tone_id for t in ALARM_TONES) else "sunrise_harp"

    if tid == "sunrise_harp":
        notes = [261.63, 329.63, 392.00, 523.25, 659.25, 523.25, 392.00, 659.25]
        step = max(0.22, 0.50 - 0.24 * inten)
        t_pos = 0.05
        idx = 0
        while t_pos < duration_sec - 0.25:
            freq = notes[idx % len(notes)] * (1.0 if inten < 0.65 else 1.5 if idx % 4 == 3 else 1.0)
            _add_harmonic_note(buf, t_pos, 0.95, freq, 0.45, inten, sr, partials=(1.0, 2.0, 3.0, 4.0, 6.0))
            t_pos += step
            idx += 1

    elif tid == "tibetan_bowl":
        freqs = [196.0, 293.66, 528.0]
        partials = (1.0, 2.756, 5.404, 8.93)
        period = 2.0 if inten < 0.5 else 1.25
        t_pos = 0.05
        idx = 0
        while t_pos < duration_sec - 0.35:
            _add_harmonic_note(buf, t_pos, 1.9, freqs[idx % len(freqs)], 0.45, inten, sr, partials=partials)
            t_pos += period
            idx += 1

    elif tid == "ocean_chimes":
        chimes = [587.33, 659.25, 783.99, 987.77, 1174.66]
        t_arr = np.arange(n_total, dtype=np.float64) / sr
        surf = 0.08 * (1.0 + 0.5 * inten) * np.sin(2.0 * math_pi() * 0.28 * t_arr)
        buf += surf * np.sin(2.0 * math_pi() * 220.0 * t_arr)
        step = max(0.20, 0.55 - 0.30 * inten)
        t_pos = 0.08
        idx = 0
        while t_pos < duration_sec - 0.25:
            _add_harmonic_note(buf, t_pos, 0.85, chimes[(idx * 2) % len(chimes)], 0.38, inten, sr, partials=(1.0, 2.0, 3.5, 5.0))
            t_pos += step
            idx += 1

    elif tid == "forest_birds":
        step = max(0.28, 0.72 - 0.38 * inten)
        t_pos = 0.08
        idx = 0
        while t_pos < duration_sec - 0.30:
            i0 = int(t_pos * sr)
            chirp_len = min(n_total - i0, int(0.22 * sr))
            if chirp_len > 16:
                tc = np.arange(chirp_len, dtype=np.float64) / sr
                f0 = 1350.0 + (idx % 3) * 280.0
                sweep = f0 + (550.0 + 400.0 * inten) * np.sin(2.0 * math_pi() * (7.0 + 5.0 * inten) * tc)
                phase = 2.0 * math_pi() * np.cumsum(sweep) / sr
                env = np.sin(math_pi() * tc / (chirp_len / sr))
                sig = 0.35 * np.sin(phase) + 0.20 * inten * np.sin(2.0 * phase)
                buf[i0 : i0 + chirp_len] += sig * env
            t_pos += step
            idx += 1

    elif tid == "crystal_marimba":
        seq = [392.00, 493.88, 587.33, 783.99, 659.25, 587.33]
        step = max(0.16, 0.36 - 0.16 * inten)
        t_pos = 0.04
        idx = 0
        while t_pos < duration_sec - 0.2:
            _add_harmonic_note(buf, t_pos, 0.42, seq[idx % len(seq)], 0.50, inten, sr, partials=(1.0, 2.0, 3.98, 5.9))
            t_pos += step
            idx += 1

    elif tid == "cosmic_pulse":
        t_arr = np.arange(n_total, dtype=np.float64) / sr
        lfo_hz = 1.0 + 2.6 * inten
        pulse = 0.45 + 0.55 * (0.5 + 0.5 * np.sin(2.0 * math_pi() * lfo_hz * t_arr))
        chord = (
            0.40 * np.sin(2.0 * math_pi() * 220.0 * t_arr)
            + 0.30 * np.sin(2.0 * math_pi() * 277.18 * t_arr)
            + 0.25 * np.sin(2.0 * math_pi() * 329.63 * t_arr)
            + 0.35 * inten * np.sin(2.0 * math_pi() * 659.25 * t_arr)
            + 0.25 * inten * np.sin(2.0 * math_pi() * 880.0 * t_arr)
        )
        buf += 0.65 * chord * pulse

    elif tid == "classic_bell":
        rate = 0.55 if inten < 0.45 else 0.32
        t_pos = 0.05
        while t_pos < duration_sec - 0.2:
            i0 = int(t_pos * sr)
            dn = min(n_total - i0, int(0.16 * sr))
            if dn > 10:
                tb = np.arange(dn, dtype=np.float64) / sr
                strike = (
                    0.5 * np.sin(2.0 * math_pi() * 880.0 * tb)
                    + (0.2 + 0.4 * inten) * np.sin(2.0 * math_pi() * 1760.0 * tb)
                    + 0.45 * inten * np.sin(2.0 * math_pi() * 2640.0 * tb)
                    + 0.30 * inten * np.sin(2.0 * math_pi() * 3520.0 * tb)
                )
                env = np.exp(-10.0 * tb) * np.clip(tb / 0.008, 0.0, 1.0)
                buf[i0 : i0 + dn] += 0.75 * strike * env
            t_pos += rate * (0.35 if int(t_pos * 10) % 2 == 0 else 1.35)

    elif tid == "digital_radar":
        period = max(0.38, 0.90 - 0.45 * inten)
        t_pos = 0.06
        while t_pos < duration_sec - 0.25:
            _add_harmonic_note(buf, t_pos, 0.14, 740.0 + 300.0 * inten, 0.55, inten, sr, partials=(1.0, 2.0, 3.0, 5.0))
            _add_harmonic_note(buf, t_pos + 0.16, 0.14, 987.77 + 340.0 * inten, 0.55, inten, sr, partials=(1.0, 2.0, 3.0, 5.0))
            t_pos += period

    elif tid == "beacon_alert":
        period = max(0.32, 0.75 - 0.38 * inten)
        t_pos = 0.05
        idx = 0
        while t_pos < duration_sec - 0.25:
            freq = 440.0 + (idx % 3) * (110.0 + 90.0 * inten)
            _add_harmonic_note(buf, t_pos, 0.30, freq, 0.55, inten, sr, partials=(1.0, 2.0, 3.0, 4.0, 5.0))
            t_pos += period
            idx += 1

    else:  # zen_piano
        chord = [261.63, 329.63, 392.00, 493.88, 587.33]
        period = 1.6 if inten < 0.5 else 0.95
        t_pos = 0.06
        step_idx = 0
        while t_pos < duration_sec - 0.3:
            for k, f in enumerate(chord):
                if k >= 3 and inten < 0.25:
                    continue
                _add_harmonic_note(buf, t_pos + k * 0.04, 1.3, f, 0.24, inten, sr, partials=(1.0, 2.0, 3.0, 4.0))
            t_pos += period
            step_idx += 1

    # Gentle edge fades for click-free seamless looping
    fade_n = min(n_total // 10, int(0.03 * sr))
    if fade_n > 2:
        ramp = np.linspace(0.0, 1.0, fade_n)
        buf[:fade_n] *= ramp
        buf[-fade_n:] *= ramp[::-1]

    # At high intensity, add mild presence saturation (assertive wake character)
    if inten > 0.55:
        drive = 1.0 + 1.8 * (inten - 0.55) / 0.45
        buf = np.tanh(drive * buf) / np.tanh(drive)

    peak = float(np.max(np.abs(buf))) if len(buf) else 0.0
    if peak > 1e-6:
        buf = (buf / max(1.0, peak)) * vol
    return np.clip(buf, -0.98, 0.98)


def write_wav_bytes(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode float64 [-1, 1] mono samples to 16-bit PCM WAV bytes."""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    io_buf = io.BytesIO()
    with wave.open(io_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return io_buf.getvalue()


def _find_audio_player() -> Optional[str]:
    for cand in ("pw-play", "paplay", "aplay"):
        if shutil.which(cand):
            return cand
    return None


class AlarmPlayer:
    """Non-blocking PipeWire/PulseAudio alarm & gentle-wake ramp playback engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._thread: Optional[threading.Thread] = None
        self._player_cmd = _find_audio_player()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _play_wav_once(self, wav_bytes: bytes) -> None:
        if self._stop_event.is_set():
            return
        if not self._player_cmd:
            time.sleep(min(2.5, max(0.3, len(wav_bytes) / (SAMPLE_RATE * 2))))
            return
        fd, tmp_path = tempfile.mkstemp(prefix="pineclock_", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav_bytes)
            proc = subprocess.Popen(
                [self._player_cmd, tmp_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._lock:
                self._proc = proc
            while not self._stop_event.is_set():
                if proc.poll() is not None:
                    break
                time.sleep(0.08)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        finally:
            with self._lock:
                self._proc = None
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _trigger_haptic(self) -> None:
        if shutil.which("fbcli"):
            try:
                subprocess.Popen(
                    ["fbcli", "-E", "alarm-clock-elapsed"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass

    def start_alarm(
        self,
        tone_id: str,
        *,
        gentle_wake: bool = True,
        gentle_duration_sec: int = 120,
        max_volume_pct: int = 85,
        vibrate: bool = True,
        max_loops: int = 0,
        on_progress: Optional[Callable[[float], None]] = None,
    ) -> None:
        """Start looping alarm playback, smoothly ramping volume + tone harshness."""
        self.stop()
        self._stop_event = threading.Event()
        stop_ev = self._stop_event
        max_vol = max(0.10, min(1.0, max_volume_pct / 100.0))
        ramp_sec = max(10.0, float(gentle_duration_sec))

        def worker() -> None:
            t_start = time.monotonic()
            loop_i = 0
            chunk_sec = 3.0
            while not stop_ev.is_set():
                if max_loops > 0 and loop_i >= max_loops:
                    break
                elapsed = time.monotonic() - t_start
                if gentle_wake:
                    prog = min(1.0, elapsed / ramp_sec)
                    vol = (0.08 + 0.92 * (prog ** 1.15)) * max_vol
                    intensity = min(1.0, 0.05 + 0.95 * prog)
                else:
                    prog = 1.0
                    vol = max_vol
                    intensity = 1.0

                if on_progress is not None:
                    try:
                        on_progress(prog)
                    except Exception:
                        pass

                if vibrate and (not gentle_wake or prog >= 0.45):
                    self._trigger_haptic()

                samples = synthesize_tone_chunk(
                    tone_id,
                    duration_sec=chunk_sec,
                    intensity=intensity,
                    volume=vol,
                )
                wav_data = write_wav_bytes(samples)
                self._play_wav_once(wav_data)
                loop_i += 1

        th = threading.Thread(target=worker, daemon=True)
        with self._lock:
            self._thread = th
        th.start()

    def preview_tone(self, tone_id: str, max_volume_pct: int = 85) -> None:
        self.start_alarm(
            tone_id,
            gentle_wake=False,
            gentle_duration_sec=10,
            max_volume_pct=max_volume_pct,
            vibrate=False,
            max_loops=1,
        )

    def test_gentle_ramp(
        self,
        tone_id: str,
        max_volume_pct: int = 85,
        on_progress: Optional[Callable[[float], None]] = None,
    ) -> None:
        """Accelerated 12-second gentle wake demo (0% -> 100% intensity & volume)."""
        self.start_alarm(
            tone_id,
            gentle_wake=True,
            gentle_duration_sec=12,
            max_volume_pct=max_volume_pct,
            vibrate=False,
            max_loops=4,
            on_progress=on_progress,
        )

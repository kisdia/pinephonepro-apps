"""RT5640 analog modem audio mixer bridge, PipeWire streaming, VAD, hold detection & Piper TTS."""

from __future__ import annotations

import array
import io
import json
import logging
import math
import queue
import shutil
import subprocess
import threading
import wave
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

log = logging.getLogger(__name__)

CommandRunner = Callable[[Sequence[str], float], Tuple[int, str, str]]


def default_runner(cmd: Sequence[str], timeout: float = 4.0) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Resample mono signed 16-bit little-endian PCM using linear interpolation (pure stdlib)."""
    if not pcm_bytes or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm_bytes
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 4:
        return pcm_bytes
    src = array.array("h")
    src.frombytes(pcm_bytes[:usable])
    n_in = len(src)
    n_out = max(1, int(round(n_in * (float(dst_rate) / float(src_rate)))))
    if n_in == 1:
        return (array.array("h", [src[0]] * n_out)).tobytes()

    dst = array.array("h")
    scale = float(n_in) / float(n_out)
    for i in range(n_out):
        pos = i * scale
        idx = int(pos)
        frac = pos - idx
        if idx >= n_in - 1:
            val = float(src[n_in - 1])
        else:
            val = src[idx] + (src[idx + 1] - src[idx]) * frac
        iv = int(round(val))
        if iv > 32767:
            iv = 32767
        elif iv < -32768:
            iv = -32768
        dst.append(iv)
    return dst.tobytes()


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_bytes_to_pcm16(wav_bytes: bytes, target_rate: int = 16000) -> bytes:
    buf = io.BytesIO(wav_bytes)
    with wave.open(buf, "rb") as wf:
        channels = wf.getnchannels()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    usable = len(raw) - (len(raw) % 2)
    arr = array.array("h")
    arr.frombytes(raw[:usable])
    if channels > 1 and len(arr) >= channels:
        arr = array.array("h", arr[::channels])
    return resample_pcm16(arr.tobytes(), rate, target_rate)


def find_piper_binary() -> Optional[str]:
    for cand in (shutil.which("piper"), "/home/mobian/.local/bin/piper", "/usr/bin/piper"):
        if cand and Path(cand).exists():
            return str(cand)
    return None


def synthesize_piper_pcm16(text: str, model_path: str, target_rate: int = 16000) -> bytes:
    """Synthesize speech locally offline via Piper into 16 kHz mono PCM16 bytes."""
    clean = (text or "").strip()
    if not clean or not model_path or not Path(model_path).exists():
        return b""
    piper_bin = find_piper_binary()
    if not piper_bin:
        return b""

    native_rate = 22050
    cfg_p = Path(f"{model_path}.json")
    if cfg_p.exists():
        try:
            meta = json.loads(cfg_p.read_text(encoding="utf-8"))
            native_rate = int(meta.get("audio", {}).get("sample_rate", 22050))
        except Exception:
            pass

    try:
        proc = subprocess.run(
            [piper_bin, "--model", model_path, "--output-raw"],
            input=clean.encode("utf-8"),
            capture_output=True,
            timeout=20.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            log.warning("Piper TTS failed (%d): %s", proc.returncode, proc.stderr.decode(errors="replace"))
            return b""
        return resample_pcm16(proc.stdout, native_rate, target_rate)
    except Exception as exc:
        log.warning("Piper subprocess exception: %s", exc)
        return b""


class RT5640CallBridge:
    """Routes modem voice audio between cellular audio path and PipeWire (RT5640 or SDM845 Q6Voice)."""

    CTL_RX_CAPTURE = "name='Stereo ADC MIXR ADC1 Switch'"
    CTL_MIC_LOOPBACK = "name='DAC MIXL Stereo ADC Switch'"
    CTL_TX_PLAYBACK = "name='DAC MIXL INF1 Switch'"
    CTL_QCOM_VOICE_RX = "name='SLIMBUS_0_RX Voice Mixer VoiceMMode1'"
    CTL_QCOM_VOICE_TX = "name='VoiceMMode1 Capture Mixer SLIMBUS_0_TX'"

    def __init__(self, card: str = "0", runner: CommandRunner = default_runner) -> None:
        self.card = card
        self.runner = runner
        self.engaged = False
        self.backend = "rt5640"

    def _cset(self, control: str, val: str) -> bool:
        rc, _, err = self.runner(["amixer", "-c", self.card, "cset", control, val], 3.0)
        if rc != 0:
            log.debug("amixer cset %s=%s failed: %s", control, val, err)
            return False
        return True

    def probe_controls(self) -> Tuple[bool, str]:
        rc, out, err = self.runner(["amixer", "-c", self.card, "cget", self.CTL_TX_PLAYBACK], 2.5)
        if rc == 0 and "DAC MIXL INF1 Switch" in out:
            self.backend = "rt5640"
            return True, f"RT5640 card {self.card} modem mixer controls accessible"
        rc_q, out_q, _ = self.runner(["amixer", "-c", self.card, "cget", self.CTL_QCOM_VOICE_RX], 2.5)
        if rc_q == 0 and "VoiceMMode1" in out_q:
            self.backend = "qcom_sdm845"
            return True, f"Qualcomm SDM845 card {self.card} Q6Voice/CallAudio controls accessible"
        return False, err or "Modem audio mixer controls not detected"

    def engage_ai_bridge(self, mute_room_mic: bool = True) -> bool:
        """Route remote caller -> PipeWire and PipeWire -> Modem TX."""
        if self.backend == "qcom_sdm845":
            # On SDM845 (OnePlus 6), CallAudio/PipeWire manages VoiceCall UCM routes directly.
            ok1 = self._cset(self.CTL_QCOM_VOICE_RX, "1")
            ok2 = self._cset(self.CTL_QCOM_VOICE_TX, "1")
            self.engaged = ok1 and ok2
            return self.engaged
        ok1 = self._cset(self.CTL_RX_CAPTURE, "on")
        ok2 = self._cset(self.CTL_MIC_LOOPBACK, "off" if mute_room_mic else "on")
        ok3 = self._cset(self.CTL_TX_PLAYBACK, "on")
        if ok1 and ok3:
            self.engaged = True
            return True
        # Auto-detect SDM845 Q6Voice fallback if RT5640 controls are absent
        ok_q1 = self._cset(self.CTL_QCOM_VOICE_RX, "1")
        ok_q2 = self._cset(self.CTL_QCOM_VOICE_TX, "1")
        if ok_q1 and ok_q2:
            self.backend = "qcom_sdm845"
            self.engaged = True
            return True
        self.engaged = False
        return False

    def restore_human_audio(self) -> bool:
        """Restore stock VoiceCall routing so the human user talks normally via mic & earpiece/speaker."""
        if self.backend == "qcom_sdm845":
            self.engaged = False
            return True
        ok1 = self._cset(self.CTL_TX_PLAYBACK, "off")
        ok2 = self._cset(self.CTL_MIC_LOOPBACK, "on")
        ok3 = self._cset(self.CTL_RX_CAPTURE, "off")
        self.engaged = False
        return ok1 and ok2 and ok3


class UtteranceSegmenter:
    """Energy-based 16 kHz PCM16 speech endpointing + hold music / extended silence detector."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        speech_threshold: float = 420.0,
        silence_end_ms: int = 850,
        min_speech_ms: int = 240,
        max_utterance_ms: int = 14000,
        silence_hold_sec: float = 14.0,
        continuous_hold_sec: float = 12.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.speech_threshold = speech_threshold
        self.silence_end_ms = silence_end_ms
        self.min_speech_ms = min_speech_ms
        self.max_utterance_ms = max_utterance_ms
        self.silence_hold_sec = silence_hold_sec
        self.continuous_hold_sec = continuous_hold_sec

        self._active_chunks: List[bytes] = []
        self._active_ms = 0.0
        self._silence_ms = 0.0
        self._idle_silence_sec = 0.0
        self._continuous_audio_sec = 0.0
        self._hold_notified = False

    def reset(self) -> None:
        self._active_chunks.clear()
        self._active_ms = 0.0
        self._silence_ms = 0.0
        self._idle_silence_sec = 0.0
        self._continuous_audio_sec = 0.0
        self._hold_notified = False

    def feed_pcm16(self, pcm_bytes: bytes) -> Tuple[List[bytes], Optional[Tuple[str, float]]]:
        """Process a chunk of 16 kHz mono PCM16 bytes.

        Returns `(completed_utterances, hold_event_or_None)`.
        `hold_event` is `("silence" | "continuous_audio", elapsed_seconds)`.
        """
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return [], None
        arr = array.array("h")
        arr.frombytes(pcm_bytes[:usable])
        n = len(arr)
        if n == 0:
            return [], None

        chunk_ms = (n * 1000.0) / float(self.sample_rate)
        sq_sum = 0.0
        for s in arr:
            sq_sum += s * s
        rms = math.sqrt(sq_sum / float(n))
        is_speech = rms >= self.speech_threshold

        utterances: List[bytes] = []
        hold_event: Optional[Tuple[str, float]] = None

        if is_speech:
            self._idle_silence_sec = 0.0
            self._silence_ms = 0.0
            self._active_chunks.append(pcm_bytes[:usable])
            self._active_ms += chunk_ms
            self._continuous_audio_sec += chunk_ms / 1000.0

            if self._continuous_audio_sec >= self.continuous_hold_sec:
                self._active_chunks.clear()
                self._active_ms = 0.0
                if not self._hold_notified:
                    self._hold_notified = True
                    hold_event = ("continuous_audio", self._continuous_audio_sec)
            elif self._active_ms >= self.max_utterance_ms:
                utterances.append(b"".join(self._active_chunks))
                self._active_chunks.clear()
                self._active_ms = 0.0
        else:
            self._continuous_audio_sec = 0.0
            if self._active_chunks:
                self._active_chunks.append(pcm_bytes[:usable])
                self._silence_ms += chunk_ms
                if self._silence_ms >= self.silence_end_ms:
                    if self._active_ms >= self.min_speech_ms:
                        utterances.append(b"".join(self._active_chunks))
                    self._active_chunks.clear()
                    self._active_ms = 0.0
                    self._silence_ms = 0.0
                    self._hold_notified = False
            else:
                self._idle_silence_sec += chunk_ms / 1000.0
                if self._idle_silence_sec >= self.silence_hold_sec and not self._hold_notified:
                    self._hold_notified = True
                    hold_event = ("silence", self._idle_silence_sec)

        return utterances, hold_event


class CallAudioStream:
    """Full-duplex PipeWire stereo audio pipe (Right=Modem RX in, Left=Modem TX out)."""

    def __init__(
        self,
        *,
        on_rx_pcm: Callable[[bytes], None],
        monitor_audio: bool = False,
        sample_rate: int = 16000,
    ) -> None:
        self.on_rx_pcm = on_rx_pcm
        self.monitor_audio = monitor_audio
        self.sample_rate = sample_rate
        self._running = False
        self._tx_queue: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=120)
        self._rec_proc: Optional[subprocess.Popen] = None
        self._play_proc: Optional[subprocess.Popen] = None
        self._threads: List[threading.Thread] = []

    def start(self) -> bool:
        if self._running:
            return True
        if not shutil.which("pw-record") or not shutil.which("pw-cat"):
            log.warning("PipeWire pw-record / pw-cat missing")
            return False

        self._running = True
        try:
            self._rec_proc = subprocess.Popen(
                ["pw-record", f"--rate={self.sample_rate}", "--channels=2", "--format=s16", "-"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._play_proc = subprocess.Popen(
                ["pw-cat", "--playback", "--raw", f"--rate={self.sample_rate}", "--channels=2", "--format=s16", "-"],
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            log.warning("Failed starting PipeWire streams: %s", exc)
            self.stop()
            return False

        t_rec = threading.Thread(target=self._capture_loop, name="pinecall-rx", daemon=True)
        t_play = threading.Thread(target=self._playback_loop, name="pinecall-tx", daemon=True)
        t_rec.start()
        t_play.start()
        self._threads = [t_rec, t_play]
        return True

    def stop(self) -> None:
        self._running = False
        try:
            self._tx_queue.put_nowait(None)
        except Exception:
            pass
        for proc in (self._rec_proc, self._play_proc):
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self._rec_proc = None
        self._play_proc = None

    def clear_playback(self) -> None:
        """Drop queued AI audio (used for barge-in or instant human takeover)."""
        while not self._tx_queue.empty():
            try:
                self._tx_queue.get_nowait()
            except queue.Empty:
                break

    def queue_tx_pcm16(self, mono_pcm_16k: bytes) -> None:
        if not self._running or not mono_pcm_16k:
            return
        try:
            self._tx_queue.put_nowait(mono_pcm_16k)
        except queue.Full:
            pass

    def _capture_loop(self) -> None:
        assert self._rec_proc is not None and self._rec_proc.stdout is not None
        frame_bytes = int(self.sample_rate * 0.04) * 4
        while self._running and self._rec_proc is not None:
            raw = self._rec_proc.stdout.read(frame_bytes)
            if not raw:
                break
            usable = len(raw) - (len(raw) % 4)
            if usable <= 0:
                continue
            stereo = array.array("h")
            stereo.frombytes(raw[:usable])
            # RT5640 VoiceCall routes RECMIXR (IN3 modem RX) onto Right channel [1::2]
            rx_mono = array.array("h", stereo[1::2])
            try:
                self.on_rx_pcm(rx_mono.tobytes())
            except Exception as exc:
                log.debug("RX callback error: %s", exc)

    def _playback_loop(self) -> None:
        assert self._play_proc is not None and self._play_proc.stdin is not None
        silence = b"\x00" * (int(self.sample_rate * 0.04) * 4)
        while self._running and self._play_proc is not None:
            try:
                mono = self._tx_queue.get(timeout=0.04)
            except queue.Empty:
                try:
                    self._play_proc.stdin.write(silence)
                    self._play_proc.stdin.flush()
                except Exception:
                    break
                continue
            if mono is None:
                break
            usable = len(mono) - (len(mono) % 2)
            arr = array.array("h")
            arr.frombytes(mono[:usable])
            stereo = array.array("h", [0] * (len(arr) * 2))
            stereo[0::2] = arr
            if self.monitor_audio:
                stereo[1::2] = array.array("h", (s // 2 for s in arr))
            try:
                self._play_proc.stdin.write(stereo.tobytes())
                self._play_proc.stdin.flush()
            except Exception:
                break

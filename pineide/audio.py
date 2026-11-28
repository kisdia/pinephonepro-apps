"""Low-latency PipeWire / PulseAudio 16 kHz mono WAV push-to-talk recorder."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional, Tuple


class PushToTalkRecorder:
    """Records 16 kHz 16-bit mono WAV clips on button hold and returns raw bytes on release."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._tmp_dir: Optional[Path] = None
        self._wav_path: Optional[Path] = None
        self._started_at: float = 0.0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def elapsed_seconds(self) -> float:
        with self._lock:
            if self._proc is None:
                return 0.0
            return max(0.0, time.monotonic() - self._started_at)

    def start(self) -> bool:
        with self._lock:
            self._cleanup_locked()
            tmpdir = Path(tempfile.mkdtemp(prefix="pineide-ptt-"))
            os.chmod(tmpdir, 0o700)
            wav_path = tmpdir / "voice.wav"

            pw_record = shutil.which("pw-record")
            parecord = shutil.which("parecord")
            if pw_record:
                cmd = [
                    pw_record,
                    "--rate=16000",
                    "--channels=1",
                    "--format=s16",
                    str(wav_path),
                ]
            elif parecord:
                cmd = [
                    parecord,
                    "--file-format=wav",
                    "--rate=16000",
                    "--channels=1",
                    "--latency-msec=40",
                    str(wav_path),
                ]
            else:
                shutil.rmtree(tmpdir, ignore_errors=True)
                return False

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                shutil.rmtree(tmpdir, ignore_errors=True)
                return False

            self._tmp_dir = tmpdir
            self._wav_path = wav_path
            self._proc = proc
            self._started_at = time.monotonic()
            return True

    def stop(self) -> Optional[Tuple[bytes, float]]:
        """Stop recording cleanly and return (wav_bytes, duration_sec) or None if too short."""
        with self._lock:
            proc = self._proc
            wav_path = self._wav_path
            tmpdir = self._tmp_dir
            started = self._started_at
            self._proc = None
            self._wav_path = None
            self._tmp_dir = None

        if proc is None:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            return None

        duration = max(0.0, time.monotonic() - started)
        try:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=1.8)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

        try:
            if duration < 0.25 or wav_path is None or not wav_path.exists():
                return None
            data = wav_path.read_bytes()
            if len(data) <= 44:
                return None
            return data, duration
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    def _cleanup_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    self._proc.wait(timeout=0.8)
            except Exception:
                pass
            self._proc = None
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None
        self._wav_path = None

    def close(self) -> None:
        with self._lock:
            self._cleanup_locked()

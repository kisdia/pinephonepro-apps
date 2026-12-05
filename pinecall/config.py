"""Persistent configuration and Voice API settings for PineCall."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Optional

DEFAULT_PIPER_MODEL = "/home/mobian/.local/share/piper-voices/en_US-ryan-medium.onnx"

PROVIDER_CHOICES = [
    ("gemini_live", "Gemini Live (Bidirectional Audio)"),
    ("gemini_neon", "Gemini 4 Neon (Interactions API)"),
    ("openai_realtime", "OpenAI Realtime (Bidirectional Audio)"),
    ("gemini_rest", "Gemini REST + Piper/TTS (Low Bandwidth)"),
    ("openai_compat", "OpenAI-Compatible STT + LLM + TTS"),
]

TTS_CHOICES = [
    ("piper_local", "Local Piper TTS (Offline)"),
    ("openai_tts", "OpenAI / Custom Audio Speech"),
    ("elevenlabs", "ElevenLabs Streaming REST"),
]


def provider_default_model(provider: str) -> str:
    """Return the recommended default model identifier for a Voice API provider."""
    defaults: Dict[str, str] = {
        "gemini_live": "gemini-2.5-flash-native-audio-preview-09-2025",
        "gemini_neon": "gemini-4-neon",
        "openai_realtime": "gpt-4o-realtime-preview",
        "gemini_rest": "gemini-2.5-flash",
        "openai_compat": "gpt-4o-mini",
    }
    return defaults.get(provider, "gemini-2.5-flash")


def default_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "pinecall" / "config.json"


def default_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "pinecall"


def detect_pineide_gemini_key(config_home: Optional[Path] = None) -> Optional[str]:
    """Read an existing Gemini API key from PineIDE config if present on device."""
    cfg_root = config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    ide_cfg = cfg_root / "pineide" / "config.json"
    if not ide_cfg.exists():
        return None
    try:
        data = json.loads(ide_cfg.read_text(encoding="utf-8"))
        key = str(data.get("api_key", "")).strip()
        return key or None
    except Exception:
        return None


def detect_local_piper_model() -> str:
    """Locate an installed Piper .onnx voice model if available."""
    preferred = Path(DEFAULT_PIPER_MODEL)
    if preferred.exists():
        return str(preferred)
    voices_dir = Path.home() / ".local" / "share" / "piper-voices"
    if voices_dir.is_dir():
        for onnx in sorted(voices_dir.glob("*.onnx")):
            return str(onnx)
    return ""


@dataclass
class PineCallConfig:
    """User-configurable Voice API, call screening, knowledge, and retry defaults."""

    # Voice Model API
    provider: str = "gemini_live"
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gemini-2.5-flash-native-audio-preview-09-2025"
    voice_name: str = "Aoede"
    stt_model: str = "whisper-1"
    tts_provider: str = "piper_local"
    tts_api_key: str = ""
    tts_voice: str = ""

    # Incoming Screening & Notifications
    screening_enabled: bool = False
    ring_delay_seconds: int = 12
    screen_unknown_only: bool = False
    notify_min_priority: str = "high"
    monitor_audio_by_default: bool = False

    # Background Knowledge & Identity
    user_name: str = ""
    assistant_name: str = "PineCall Assistant"
    greeting_template: str = (
        "Hello, you are speaking with {assistant_name}, {user_name}'s AI phone assistant. "
        "How can I help today?"
    )
    background_knowledge: str = (
        "I am currently unavailable to take calls directly unless urgent. "
        "Politely ask who is calling, which organization they represent, and why they are calling. "
        "Deliveries/DHL/couriers and hospital/GP clinics are high priority; estate agents and cold sales should be politely declined."
    )
    preferred_callback_times: str = "Weekdays 12:00-14:00 or after 17:30"

    # Outbound Mission Defaults
    default_max_hold_minutes: int = 45
    default_retry_interval_minutes: int = 5
    default_max_retries: int = 6

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "PineCallConfig":
        """Load configuration from disk, creating secure 0600 defaults if missing."""
        cfg_path = path or default_config_path()
        if not cfg_path.exists():
            cfg = cls(tts_voice=detect_local_piper_model())
            return cfg
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return cls(tts_voice=detect_local_piper_model())

        valid_fields = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        cfg = cls(**filtered)
        if not cfg.model:
            cfg.model = provider_default_model(cfg.provider)
        if not cfg.tts_voice:
            cfg.tts_voice = detect_local_piper_model()
        cfg.ring_delay_seconds = max(0, min(45, int(cfg.ring_delay_seconds)))
        cfg.default_max_hold_minutes = max(1, min(180, int(cfg.default_max_hold_minutes)))
        cfg.default_retry_interval_minutes = max(1, min(240, int(cfg.default_retry_interval_minutes)))
        cfg.default_max_retries = max(0, min(30, int(cfg.default_max_retries)))
        return cfg

    def save(self, path: Optional[Path] = None) -> Path:
        """Persist config safely with owner-only (0600) permissions."""
        cfg_path = path or default_config_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(self), indent=2, sort_keys=False) + "\n"
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(cfg_path)
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
        return cfg_path

    def effective_api_key(self) -> str:
        """Return configured key or environment fallback (never persisted implicitly)."""
        if self.api_key.strip():
            return self.api_key.strip()
        if self.provider in ("gemini_live", "gemini_rest", "gemini_neon"):
            return os.environ.get("GEMINI_API_KEY", "").strip()
        return os.environ.get("OPENAI_API_KEY", "").strip()

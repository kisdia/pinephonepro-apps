"""Persistent 0600 JSON storage, world city catalog, and alarm scheduling for PineClock."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _config_path() -> Path:
    ov = os.environ.get("PINECLOCK_CONFIG_DIR", "").strip()
    if ov:
        base = Path(ov)
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "pineclock"
    return base / "state.json"


WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass
class AlarmItem:
    id: str
    hour: int = 7
    minute: int = 0
    label: str = "Morning Alarm"
    enabled: bool = True
    days: List[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    tone_id: str = "sunrise_harp"
    gentle_wake: bool = True
    gentle_duration_sec: int = 120
    max_volume_pct: int = 85
    snooze_min: int = 9
    vibrate: bool = True

    def next_trigger(self, now: datetime) -> Optional[datetime]:
        """Return next local trigger datetime at or strictly after `now`, or None if disabled."""
        if not self.enabled:
            return None
        base_today = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if not self.days:
            return base_today if base_today > now else (base_today + timedelta(days=1))
        valid_days = {d for d in self.days if 0 <= d <= 6}
        if not valid_days:
            return None
        for offset in range(8):
            cand = base_today + timedelta(days=offset)
            if cand.weekday() in valid_days and cand > now:
                return cand
        return None


@dataclass
class TaskItem:
    id: str
    title: str
    notes: str = ""
    due_date: str = ""
    due_time: str = ""
    priority: str = "normal"  # low | normal | high
    done: bool = False
    remind: bool = False
    notified_date: str = ""
    created_at: str = ""


@dataclass
class CityItem:
    id: str
    name: str
    country: str
    tz: str
    lat: float
    lng: float
    is_home: bool = False


@dataclass
class ClockState:
    alarms: List[AlarmItem] = field(default_factory=list)
    tasks: List[TaskItem] = field(default_factory=list)
    cities: List[CityItem] = field(default_factory=list)
    timer_tone_id: str = "cosmic_pulse"
    timer_default_sec: int = 300


# Comprehensive searchable catalog of key world cities (lat, lng, IANA tz)
CITY_CATALOG: List[Tuple[str, str, str, float, float]] = [
    ("London", "United Kingdom", "Europe/London", 51.5074, -0.1278),
    ("Edinburgh", "United Kingdom", "Europe/London", 55.9533, -3.1883),
    ("Dublin", "Ireland", "Europe/Dublin", 53.3498, -6.2603),
    ("Reykjavik", "Iceland", "Atlantic/Reykjavik", 64.1466, -21.9426),
    ("Lisbon", "Portugal", "Europe/Lisbon", 38.7223, -9.1393),
    ("Madrid", "Spain", "Europe/Madrid", 40.4168, -3.7038),
    ("Paris", "France", "Europe/Paris", 48.8566, 2.3522),
    ("Amsterdam", "Netherlands", "Europe/Amsterdam", 52.3676, 4.9041),
    ("Brussels", "Belgium", "Europe/Brussels", 50.8503, 4.3517),
    ("Berlin", "Germany", "Europe/Berlin", 52.5200, 13.4050),
    ("Munich", "Germany", "Europe/Berlin", 48.1351, 11.5820),
    ("Zurich", "Switzerland", "Europe/Zurich", 47.3769, 8.5417),
    ("Rome", "Italy", "Europe/Rome", 41.9028, 12.4964),
    ("Vienna", "Austria", "Europe/Vienna", 48.2082, 16.3738),
    ("Prague", "Czechia", "Europe/Prague", 50.0755, 14.4378),
    ("Budapest", "Hungary", "Europe/Budapest", 47.4979, 19.0402),
    ("Warsaw", "Poland", "Europe/Warsaw", 52.2297, 21.0122),
    ("Stockholm", "Sweden", "Europe/Stockholm", 59.3293, 18.0686),
    ("Oslo", "Norway", "Europe/Oslo", 59.9139, 10.7522),
    ("Copenhagen", "Denmark", "Europe/Copenhagen", 55.6761, 12.5683),
    ("Helsinki", "Finland", "Europe/Helsinki", 60.1699, 24.9384),
    ("Athens", "Greece", "Europe/Athens", 37.9838, 23.7275),
    ("Istanbul", "Turkiye", "Europe/Istanbul", 41.0082, 28.9784),
    ("Kyiv", "Ukraine", "Europe/Kyiv", 50.4501, 30.5234),
    ("Cairo", "Egypt", "Africa/Cairo", 30.0444, 31.2357),
    ("Casablanca", "Morocco", "Africa/Casablanca", 33.5731, -7.5898),
    ("Lagos", "Nigeria", "Africa/Lagos", 6.5244, 3.3792),
    ("Nairobi", "Kenya", "Africa/Nairobi", -1.2921, 36.8219),
    ("Johannesburg", "South Africa", "Africa/Johannesburg", -26.2041, 28.0473),
    ("Cape Town", "South Africa", "Africa/Johannesburg", -33.9249, 18.4241),
    ("Tel Aviv", "Israel", "Asia/Jerusalem", 32.0853, 34.7818),
    ("Riyadh", "Saudi Arabia", "Asia/Riyadh", 24.7136, 46.6753),
    ("Dubai", "UAE", "Asia/Dubai", 25.2048, 55.2708),
    ("Tehran", "Iran", "Asia/Tehran", 35.6892, 51.3890),
    ("Karachi", "Pakistan", "Asia/Karachi", 24.8607, 67.0011),
    ("Mumbai", "India", "Asia/Kolkata", 19.0760, 72.8777),
    ("New Delhi", "India", "Asia/Kolkata", 28.6139, 77.2090),
    ("Bengaluru", "India", "Asia/Kolkata", 12.9716, 77.5946),
    ("Dhaka", "Bangladesh", "Asia/Dhaka", 23.8103, 90.4125),
    ("Bangkok", "Thailand", "Asia/Bangkok", 13.7563, 100.5018),
    ("Jakarta", "Indonesia", "Asia/Jakarta", -6.2088, 106.8456),
    ("Singapore", "Singapore", "Asia/Singapore", 1.3521, 103.8198),
    ("Kuala Lumpur", "Malaysia", "Asia/Kuala_Lumpur", 3.1390, 101.6869),
    ("Hong Kong", "China", "Asia/Hong_Kong", 22.3193, 114.1694),
    ("Taipei", "Taiwan", "Asia/Taipei", 25.0330, 121.5654),
    ("Shanghai", "China", "Asia/Shanghai", 31.2304, 121.4737),
    ("Beijing", "China", "Asia/Shanghai", 39.9042, 116.4074),
    ("Manila", "Philippines", "Asia/Manila", 14.5995, 120.9842),
    ("Seoul", "South Korea", "Asia/Seoul", 37.5665, 126.9780),
    ("Tokyo", "Japan", "Asia/Tokyo", 35.6762, 139.6503),
    ("Osaka", "Japan", "Asia/Tokyo", 34.6937, 135.5023),
    ("Perth", "Australia", "Australia/Perth", -31.9505, 115.8605),
    ("Melbourne", "Australia", "Australia/Melbourne", -37.8136, 144.9631),
    ("Sydney", "Australia", "Australia/Sydney", -33.8688, 151.2093),
    ("Auckland", "New Zealand", "Pacific/Auckland", -36.8485, 174.7633),
    ("Honolulu", "USA", "Pacific/Honolulu", 21.3069, -157.8583),
    ("Anchorage", "USA", "America/Anchorage", 61.2181, -149.9003),
    ("Vancouver", "Canada", "America/Vancouver", 49.2827, -123.1207),
    ("Seattle", "USA", "America/Los_Angeles", 47.6062, -122.3321),
    ("San Francisco", "USA", "America/Los_Angeles", 37.7749, -122.4194),
    ("Los Angeles", "USA", "America/Los_Angeles", 34.0522, -118.2437),
    ("Denver", "USA", "America/Denver", 39.7392, -104.9903),
    ("Mexico City", "Mexico", "America/Mexico_City", 19.4326, -99.1332),
    ("Chicago", "USA", "America/Chicago", 41.8781, -87.6298),
    ("Toronto", "Canada", "America/Toronto", 43.6532, -79.3832),
    ("New York", "USA", "America/New_York", 40.7128, -74.0060),
    ("Miami", "USA", "America/New_York", 25.7617, -80.1918),
    ("Bogota", "Colombia", "America/Bogota", 4.7110, -74.0721),
    ("Lima", "Peru", "America/Lima", -12.0464, -77.0428),
    ("Santiago", "Chile", "America/Santiago", -33.4489, -70.6693),
    ("Buenos Aires", "Argentina", "America/Argentina/Buenos_Aires", -34.6037, -58.3816),
    ("Sao Paulo", "Brazil", "America/Sao_Paulo", -23.5505, -46.6333),
]

_DEFAULT_CITY_NAMES = ("London", "New York", "Tokyo", "San Francisco", "Sydney", "Paris", "Singapore", "Dubai")


def default_cities() -> List[CityItem]:
    by_name = {c[0]: c for c in CITY_CATALOG}
    out: List[CityItem] = []
    for idx, name in enumerate(_DEFAULT_CITY_NAMES):
        c = by_name[name]
        out.append(
            CityItem(
                id=f"city-{idx + 1}",
                name=c[0],
                country=c[1],
                tz=c[2],
                lat=c[3],
                lng=c[4],
                is_home=(idx == 0),
            )
        )
    return out


def default_state() -> ClockState:
    return ClockState(
        alarms=[
            AlarmItem(
                id="alarm-default-1",
                hour=7,
                minute=0,
                label="Morning Gentle Wake",
                enabled=False,
                days=[0, 1, 2, 3, 4],
                tone_id="sunrise_harp",
                gentle_wake=True,
                gentle_duration_sec=120,
                max_volume_pct=85,
                snooze_min=9,
                vibrate=True,
            ),
            AlarmItem(
                id="alarm-default-2",
                hour=9,
                minute=0,
                label="Weekend Chimes",
                enabled=False,
                days=[5, 6],
                tone_id="ocean_chimes",
                gentle_wake=True,
                gentle_duration_sec=180,
                max_volume_pct=75,
                snooze_min=10,
                vibrate=True,
            ),
        ],
        tasks=[],
        cities=default_cities(),
        timer_tone_id="cosmic_pulse",
        timer_default_sec=300,
    )


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _alarm_from_dict(d: Dict[str, Any]) -> AlarmItem:
    return AlarmItem(
        id=str(d.get("id") or new_id("alarm")),
        hour=max(0, min(23, int(d.get("hour", 7)))),
        minute=max(0, min(59, int(d.get("minute", 0)))),
        label=str(d.get("label", "Alarm")),
        enabled=bool(d.get("enabled", True)),
        days=[int(x) for x in d.get("days", []) if isinstance(x, int) and 0 <= x <= 6],
        tone_id=str(d.get("tone_id", "sunrise_harp")),
        gentle_wake=bool(d.get("gentle_wake", True)),
        gentle_duration_sec=max(10, min(900, int(d.get("gentle_duration_sec", 120)))),
        max_volume_pct=max(10, min(100, int(d.get("max_volume_pct", 85)))),
        snooze_min=max(1, min(60, int(d.get("snooze_min", 9)))),
        vibrate=bool(d.get("vibrate", True)),
    )


def _task_from_dict(d: Dict[str, Any]) -> TaskItem:
    prio = str(d.get("priority", "normal")).lower()
    if prio not in ("low", "normal", "high"):
        prio = "normal"
    return TaskItem(
        id=str(d.get("id") or new_id("task")),
        title=str(d.get("title", "Task")),
        notes=str(d.get("notes", "")),
        due_date=str(d.get("due_date", "")),
        due_time=str(d.get("due_time", "")),
        priority=prio,
        done=bool(d.get("done", False)),
        remind=bool(d.get("remind", False)),
        notified_date=str(d.get("notified_date", "")),
        created_at=str(d.get("created_at", "")),
    )


def _city_from_dict(d: Dict[str, Any]) -> CityItem:
    return CityItem(
        id=str(d.get("id") or new_id("city")),
        name=str(d.get("name", "London")),
        country=str(d.get("country", "")),
        tz=str(d.get("tz", "UTC")),
        lat=max(-90.0, min(90.0, float(d.get("lat", 0.0)))),
        lng=max(-180.0, min(180.0, float(d.get("lng", 0.0)))),
        is_home=bool(d.get("is_home", False)),
    )


def load_state(path: Optional[Path] = None) -> ClockState:
    p = Path(path) if path is not None else _config_path()
    if not p.is_file():
        return default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_state()
        alarms = [_alarm_from_dict(a) for a in raw.get("alarms", []) if isinstance(a, dict)]
        tasks = [_task_from_dict(t) for t in raw.get("tasks", []) if isinstance(t, dict)]
        cities = [_city_from_dict(c) for c in raw.get("cities", []) if isinstance(c, dict)]
        if not cities and "cities" not in raw:
            cities = default_cities()
        return ClockState(
            alarms=alarms,
            tasks=tasks,
            cities=cities,
            timer_tone_id=str(raw.get("timer_tone_id", "cosmic_pulse")),
            timer_default_sec=max(5, min(86400, int(raw.get("timer_default_sec", 300)))),
        )
    except Exception:
        return default_state()


def save_state(state: ClockState, path: Optional[Path] = None) -> None:
    p = Path(path) if path is not None else _config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    payload = {
        "alarms": [asdict(a) for a in state.alarms],
        "tasks": [asdict(t) for t in state.tasks],
        "cities": [asdict(c) for c in state.cities],
        "timer_tone_id": state.timer_tone_id,
        "timer_default_sec": state.timer_default_sec,
    }
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)

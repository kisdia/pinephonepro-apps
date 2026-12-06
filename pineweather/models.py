"""Data models, WMO codes, solar/aurora math, 0600 persistence, and offline fallback for PineWeather."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_GRID_LATS: Tuple[float, ...] = (-65.0, -42.0, -18.0, 6.0, 30.0, 54.0, 72.0)
DEFAULT_GRID_LNGS: Tuple[float, ...] = (
    -165.0, -135.0, -105.0, -75.0, -45.0, -15.0,
    15.0, 45.0, 75.0, 105.0, 135.0, 165.0,
)

WORLD_CITIES: List[Tuple[str, str, float, float, str]] = [
    ("London", "United Kingdom", 51.5074, -0.1278, "Europe/London"),
    ("New York", "United States", 40.7128, -74.0060, "America/New_York"),
    ("Tokyo", "Japan", 35.6762, 139.6503, "Asia/Tokyo"),
    ("Paris", "France", 48.8566, 2.3522, "Europe/Paris"),
    ("Berlin", "Germany", 52.5200, 13.4050, "Europe/Berlin"),
    ("Madrid", "Spain", 40.4168, -3.7038, "Europe/Madrid"),
    ("Rome", "Italy", 41.9028, 12.4964, "Europe/Rome"),
    ("Amsterdam", "Netherlands", 52.3676, 4.9041, "Europe/Amsterdam"),
    ("Reykjavik", "Iceland", 64.1466, -21.9426, "Atlantic/Reykjavik"),
    ("Tromso", "Norway", 69.6492, 18.9553, "Europe/Oslo"),
    ("Cairo", "Egypt", 30.0444, 31.2357, "Africa/Cairo"),
    ("Nairobi", "Kenya", -1.2921, 36.8219, "Africa/Nairobi"),
    ("Cape Town", "South Africa", -33.9249, 18.4241, "Africa/Johannesburg"),
    ("Dubai", "UAE", 25.2048, 55.2708, "Asia/Dubai"),
    ("Mumbai", "India", 19.0760, 72.8777, "Asia/Kolkata"),
    ("New Delhi", "India", 28.6139, 77.2090, "Asia/Kolkata"),
    ("Bangkok", "Thailand", 13.7563, 100.5018, "Asia/Bangkok"),
    ("Singapore", "Singapore", 1.3521, 103.8198, "Asia/Singapore"),
    ("Hong Kong", "China", 22.3193, 114.1694, "Asia/Hong_Kong"),
    ("Seoul", "South Korea", 37.5665, 126.9780, "Asia/Seoul"),
    ("Sydney", "Australia", -33.8688, 151.2093, "Australia/Sydney"),
    ("Auckland", "New Zealand", -36.8485, 174.7633, "Pacific/Auckland"),
    ("San Francisco", "United States", 37.7749, -122.4194, "America/Los_Angeles"),
    ("Chicago", "United States", 41.8781, -87.6298, "America/Chicago"),
    ("Miami", "United States", 25.7617, -80.1918, "America/New_York"),
    ("Toronto", "Canada", 43.6532, -79.3832, "America/Toronto"),
    ("Mexico City", "Mexico", 19.4326, -99.1332, "America/Mexico_City"),
    ("Rio de Janeiro", "Brazil", -22.9068, -43.1729, "America/Sao_Paulo"),
    ("Buenos Aires", "Argentina", -34.6037, -58.3816, "America/Argentina/Buenos_Aires"),
    ("Honolulu", "United States", 21.3069, -157.8583, "Pacific/Honolulu"),
]

GLOBE_CITY_NAMES: Tuple[str, ...] = (
    "London",
    "New York",
    "Tokyo",
    "Sydney",
    "Rio de Janeiro",
    "Cairo",
    "Mumbai",
    "Singapore",
)


@dataclass
class SavedLocation:
    name: str
    country: str
    lat: float
    lng: float
    tz: str = "auto"

    @property
    def label(self) -> str:
        return f"{self.name}, {self.country}" if self.country else self.name


@dataclass
class HourlyPoint:
    time_utc: str
    epoch_sec: int
    temp_c: float
    feels_c: float
    cloud_pct: float
    rain_mm: float
    precip_prob_pct: int
    wind_kmh: float
    wind_dir_deg: float
    gust_kmh: float
    wmo_code: int
    humidity_pct: int = 65
    pressure_hpa: float = 1013.0
    uv_index: float = 0.0
    is_day: bool = True


@dataclass
class DailyForecast:
    date_str: str
    wmo_code: int
    temp_max_c: float
    temp_min_c: float
    cloud_pct: float
    precip_mm: float
    precip_prob_pct: int
    wind_max_kmh: float
    gust_max_kmh: float
    wind_dir_deg: float
    sunrise: str = ""
    sunset: str = ""


@dataclass
class StormAlert:
    id: str
    title: str
    severity: str  # extreme | severe | moderate | info
    category: str  # thunderstorm | rain | wind | cyclone | flood | heat | cold
    lat: float
    lng: float
    location_name: str
    hour_index: int
    summary: str
    source: str = "Open-Meteo"


@dataclass
class SpaceWeatherOutlookDay:
    date_str: str
    r_minor_prob: int
    r_major_prob: int
    s_prob: int
    g_scale: int
    g_text: str


@dataclass
class SpaceWeatherData:
    updated_utc: str = ""
    r_scale: int = 0
    r_text: str = "none"
    s_scale: int = 0
    s_text: str = "none"
    g_scale: int = 0
    g_text: str = "none"
    kp_index: float = 1.7
    kp_max_24h: float = 2.0
    solar_wind_km_s: int = 350
    bt_nt: float = 5.0
    bz_nt: float = -1.0
    xray_class: str = "B5.0"
    aurora_lat_deg: float = 63.1
    outlook_days: List[SpaceWeatherOutlookDay] = field(default_factory=list)


@dataclass
class GlobalGridData:
    lats: List[float]
    lngs: List[float]
    hours_utc: List[str]
    temp: List[List[float]]
    cloud: List[List[float]]
    rain: List[List[float]]
    wind_spd: List[List[float]]
    wind_dir: List[List[float]]
    gust: List[List[float]]
    wmo: List[List[int]]


@dataclass
class WeatherBundle:
    location: SavedLocation
    timezone_name: str
    utc_offset_sec: int
    fetched_utc: str
    hourly: List[HourlyPoint]
    daily: List[DailyForecast]
    alerts: List[StormAlert]
    space: SpaceWeatherData
    grid: Optional[GlobalGridData] = None
    is_offline_fallback: bool = False


@dataclass
class WeatherState:
    locations: List[SavedLocation] = field(default_factory=list)
    selected_index: int = 0
    temp_unit: str = "C"  # C | F
    wind_unit: str = "kmh"  # kmh | mph
    active_layer: str = "temp"  # temp | clouds | rain | wind | space


def default_locations() -> List[SavedLocation]:
    by_name = {c[0]: c for c in WORLD_CITIES}
    picks = ["London", "New York", "Tokyo", "Reykjavik", "Sydney"]
    return [
        SavedLocation(name=by_name[n][0], country=by_name[n][1], lat=by_name[n][2], lng=by_name[n][3], tz=by_name[n][4])
        for n in picks
    ]


def default_state() -> WeatherState:
    return WeatherState(
        locations=default_locations(),
        selected_index=0,
        temp_unit="C",
        wind_unit="kmh",
        active_layer="temp",
    )


def _config_dir() -> Path:
    ov = os.environ.get("PINEWEATHER_CONFIG_DIR", "").strip()
    if ov:
        return Path(ov)
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "pineweather"


def _write_json_0600(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_state(path: Optional[Path] = None) -> WeatherState:
    p = Path(path) if path is not None else (_config_dir() / "state.json")
    if not p.is_file():
        return default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_state()
        locs: List[SavedLocation] = []
        for item in raw.get("locations", []):
            if isinstance(item, dict) and "name" in item:
                locs.append(
                    SavedLocation(
                        name=str(item.get("name", "London")),
                        country=str(item.get("country", "")),
                        lat=max(-89.9, min(89.9, float(item.get("lat", 0.0)))),
                        lng=max(-180.0, min(180.0, float(item.get("lng", 0.0)))),
                        tz=str(item.get("tz", "auto")),
                    )
                )
        if not locs:
            locs = default_locations()
        idx = max(0, min(len(locs) - 1, int(raw.get("selected_index", 0))))
        t_unit = "F" if raw.get("temp_unit") == "F" else "C"
        w_unit = "mph" if raw.get("wind_unit") == "mph" else "kmh"
        layer = str(raw.get("active_layer", "temp"))
        if layer not in ("temp", "clouds", "rain", "wind", "space"):
            layer = "temp"
        return WeatherState(
            locations=locs,
            selected_index=idx,
            temp_unit=t_unit,
            wind_unit=w_unit,
            active_layer=layer,
        )
    except Exception:
        return default_state()


def save_state(state: WeatherState, path: Optional[Path] = None) -> None:
    p = Path(path) if path is not None else (_config_dir() / "state.json")
    payload = {
        "locations": [asdict(l) for l in state.locations],
        "selected_index": state.selected_index,
        "temp_unit": state.temp_unit,
        "wind_unit": state.wind_unit,
        "active_layer": state.active_layer,
    }
    _write_json_0600(p, payload)


def save_cached_bundle(bundle: WeatherBundle, path: Optional[Path] = None) -> None:
    p = Path(path) if path is not None else (_config_dir() / "cache.json")
    _write_json_0600(p, asdict(bundle))


def load_cached_bundle(path: Optional[Path] = None) -> Optional[WeatherBundle]:
    p = Path(path) if path is not None else (_config_dir() / "cache.json")
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        ld = raw.get("location") or {}
        loc = SavedLocation(
            name=str(ld.get("name", "London")),
            country=str(ld.get("country", "")),
            lat=float(ld.get("lat", 51.5)),
            lng=float(ld.get("lng", -0.1)),
            tz=str(ld.get("tz", "auto")),
        )
        hourly = [HourlyPoint(**h) for h in raw.get("hourly", []) if isinstance(h, dict)]
        daily = [DailyForecast(**d) for d in raw.get("daily", []) if isinstance(d, dict)]
        alerts = [StormAlert(**a) for a in raw.get("alerts", []) if isinstance(a, dict)]
        sp = raw.get("space") or {}
        outlook = [SpaceWeatherOutlookDay(**o) for o in sp.get("outlook_days", []) if isinstance(o, dict)]
        space = SpaceWeatherData(
            updated_utc=str(sp.get("updated_utc", "")),
            r_scale=int(sp.get("r_scale", 0)),
            r_text=str(sp.get("r_text", "none")),
            s_scale=int(sp.get("s_scale", 0)),
            s_text=str(sp.get("s_text", "none")),
            g_scale=int(sp.get("g_scale", 0)),
            g_text=str(sp.get("g_text", "none")),
            kp_index=float(sp.get("kp_index", 1.7)),
            kp_max_24h=float(sp.get("kp_max_24h", 2.0)),
            solar_wind_km_s=int(sp.get("solar_wind_km_s", 350)),
            bt_nt=float(sp.get("bt_nt", 5.0)),
            bz_nt=float(sp.get("bz_nt", -1.0)),
            xray_class=str(sp.get("xray_class", "B5.0")),
            aurora_lat_deg=float(sp.get("aurora_lat_deg", aurora_min_lat(float(sp.get("kp_index", 1.7))))),
            outlook_days=outlook,
        )
        gd = raw.get("grid")
        grid = GlobalGridData(**gd) if isinstance(gd, dict) and gd.get("temp") else None
        if not hourly:
            return None
        return WeatherBundle(
            location=loc,
            timezone_name=str(raw.get("timezone_name", "UTC")),
            utc_offset_sec=int(raw.get("utc_offset_sec", 0)),
            fetched_utc=str(raw.get("fetched_utc", "")),
            hourly=hourly,
            daily=daily,
            alerts=alerts,
            space=space,
            grid=grid,
            is_offline_fallback=True,
        )
    except Exception:
        return None


_WMO_MAP: Dict[int, Tuple[str, str, str, bool]] = {
    0: ("☀", "☾", "Clear sky", False),
    1: ("🌤", "☾", "Mainly clear", False),
    2: ("⛅", "☁", "Partly cloudy", False),
    3: ("☁", "☁", "Overcast", False),
    45: ("🌫", "🌫", "Fog", False),
    48: ("🌫", "🌫", "Rime fog", False),
    51: ("🌦", "🌧", "Light drizzle", False),
    53: ("🌦", "🌧", "Drizzle", False),
    55: ("🌧", "🌧", "Dense drizzle", False),
    56: ("🌧", "🌧", "Freezing drizzle", True),
    57: ("🌧", "🌧", "Heavy freezing drizzle", True),
    61: ("🌧", "🌧", "Light rain", False),
    63: ("🌧", "🌧", "Moderate rain", False),
    65: ("🌧", "🌧", "Heavy rain", True),
    66: ("🌨", "🌨", "Freezing rain", True),
    67: ("🌨", "🌨", "Heavy freezing rain", True),
    71: ("🌨", "🌨", "Light snow", False),
    73: ("🌨", "🌨", "Moderate snow", False),
    75: ("❄", "❄", "Heavy snow", True),
    77: ("❄", "❄", "Snow grains", False),
    80: ("🌦", "🌧", "Light showers", False),
    81: ("🌧", "🌧", "Rain showers", False),
    82: ("⛈", "⛈", "Violent showers", True),
    85: ("🌨", "🌨", "Snow showers", False),
    86: ("❄", "❄", "Heavy snow showers", True),
    95: ("⛈", "⛈", "Thunderstorm", True),
    96: ("⛈", "⛈", "Storm + hail", True),
    99: ("⛈", "⛈", "Severe hailstorm", True),
}


def wmo_info(code: int, is_day: bool = True) -> Tuple[str, str, bool]:
    """Return (icon, condition_label, is_severe) for a WMO weather code."""
    entry = _WMO_MAP.get(int(code))
    if entry is None:
        if int(code) >= 95:
            return "⛈", "Thunderstorm", True
        if int(code) >= 80:
            return "🌧", "Showers", False
        if int(code) >= 51:
            return "🌧", "Rain", False
        return ("☀" if is_day else "☾"), "Fair", False
    return (entry[0] if is_day else entry[1]), entry[2], entry[3]


_COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")


def deg_to_compass(deg: float) -> str:
    idx = int((float(deg) % 360.0) / 22.5 + 0.5) % 16
    return _COMPASS[idx]


def format_temp(temp_c: float, unit: str = "C", with_unit: bool = True) -> str:
    val = temp_c * 9.0 / 5.0 + 32.0 if unit == "F" else temp_c
    if with_unit:
        return f"{round(val)}°{unit}"
    return f"{round(val)}°"


def format_wind(kmh: float, unit: str = "kmh") -> str:
    if unit == "mph":
        return f"{round(kmh * 0.621371)} mph"
    return f"{round(kmh)} km/h"


def aurora_min_lat(kp: float) -> float:
    """Approximate equatorward geomagnetic latitude edge for aurora visibility."""
    return round(max(42.0, min(70.0, 67.5 - 2.4 * max(0.0, float(kp)))), 1)


def _normalize_deg_180(deg: float) -> float:
    return ((deg + 180.0) % 360.0) - 180.0


def subsolar_point(dt_utc: datetime) -> Tuple[float, float]:
    """Compute (lat_deg, lng_deg) of the subsolar point for a UTC datetime."""
    if dt_utc.tzinfo is None:
        dt = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt = dt_utc.astimezone(timezone.utc)

    doy = dt.timetuple().tm_yday
    frac_hour = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    gamma = (2.0 * math.pi / 365.0) * (doy - 1 + (frac_hour - 12.0) / 24.0)
    eqtime_min = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma)
        - 0.040849 * math.sin(2.0 * gamma)
    )
    decl_rad = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.00148 * math.sin(3.0 * gamma)
    )
    lat_deg = math.degrees(decl_rad)
    lng_deg = _normalize_deg_180((720.0 - frac_hour * 60.0 - eqtime_min) / 4.0)
    return lat_deg, lng_deg


def build_fallback_bundle(
    loc: Optional[SavedLocation] = None,
    now_utc: Optional[datetime] = None,
) -> WeatherBundle:
    """Construct a physically plausible offline 72h weather + grid + space bundle."""
    base_loc = loc or default_locations()[0]
    dt0 = (now_utc or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    if dt0.tzinfo is None:
        dt0 = dt0.replace(tzinfo=timezone.utc)

    lats = list(DEFAULT_GRID_LATS)
    lngs = list(DEFAULT_GRID_LNGS)
    hours_utc: List[str] = []
    hourly: List[HourlyPoint] = []
    g_temp: List[List[float]] = []
    g_cloud: List[List[float]] = []
    g_rain: List[List[float]] = []
    g_wspd: List[List[float]] = []
    g_wdir: List[List[float]] = []
    g_gust: List[List[float]] = []
    g_wmo: List[List[int]] = []

    def _synth_cell(lat: float, lng: float, h: int) -> Tuple[float, float, float, float, float, float, int]:
        phase = math.radians(lng + h * 15.0)
        lat_rad = math.radians(lat)
        base_t = 27.0 * math.cos(lat_rad) ** 1.4 - 4.0 + 4.5 * math.sin(phase * 0.5)
        wave = math.sin(math.radians(lng * 2.0 + h * 6.0)) * math.cos(lat_rad)
        cloud = max(5.0, min(98.0, 48.0 + 42.0 * wave))
        rain = max(0.0, round((cloud - 68.0) * 0.28, 1)) if cloud > 70.0 else 0.0
        wind = round(14.0 + 18.0 * abs(math.cos(lat_rad + 0.4)) + (rain * 1.4), 1)
        wdir = (240.0 if abs(lat) > 30 else 85.0) + 35.0 * math.sin(phase)
        gust = round(wind * 1.45, 1)
        code = 95 if rain >= 6.0 else (63 if rain >= 1.5 else (3 if cloud > 75 else (2 if cloud > 40 else 1)))
        return round(base_t, 1), round(cloud, 0), rain, wind, round(wdir % 360.0, 0), gust, code

    for h in range(72):
        dt = dt0 + timedelta(hours=h)
        iso = dt.strftime("%Y-%m-%dT%H:%M")
        hours_utc.append(iso)
        t_c, cld, rn, wsp, wdir, gst, wmo = _synth_cell(base_loc.lat, base_loc.lng, h)
        local_hour = (dt.hour + round(base_loc.lng / 15.0)) % 24
        hourly.append(
            HourlyPoint(
                time_utc=iso,
                epoch_sec=int(dt.timestamp()),
                temp_c=t_c,
                feels_c=round(t_c - (wsp * 0.08), 1),
                cloud_pct=cld,
                rain_mm=rn,
                precip_prob_pct=min(95, int(cld * 0.85)) if rn > 0 else max(5, int(cld * 0.3)),
                wind_kmh=wsp,
                wind_dir_deg=wdir,
                gust_kmh=gst,
                wmo_code=wmo,
                humidity_pct=min(96, int(52 + cld * 0.38)),
                pressure_hpa=round(1016.0 - rn * 1.1, 1),
                uv_index=round(max(0.0, 6.0 * math.sin(math.pi * max(0, local_hour - 6) / 12.0)), 1) if 6 <= local_hour <= 18 else 0.0,
                is_day=(6 <= local_hour <= 18),
            )
        )
        t_row, c_row, r_row, ws_row, wd_row, g_row, w_row = [], [], [], [], [], [], []
        for la in lats:
            for lo in lngs:
                ct, cc, cr, cw, cd, cg, cwmo = _synth_cell(la, lo, h)
                t_row.append(ct)
                c_row.append(cc)
                r_row.append(cr)
                ws_row.append(cw)
                wd_row.append(cd)
                g_row.append(cg)
                w_row.append(cwmo)
        g_temp.append(t_row)
        g_cloud.append(c_row)
        g_rain.append(r_row)
        g_wspd.append(ws_row)
        g_wdir.append(wd_row)
        g_gust.append(g_row)
        g_wmo.append(w_row)

    daily: List[DailyForecast] = []
    for d in range(4):
        chunk = hourly[d * 24 : (d + 1) * 24]
        if not chunk:
            break
        dt_d = dt0 + timedelta(days=d)
        daily.append(
            DailyForecast(
                date_str=dt_d.strftime("%Y-%m-%d"),
                wmo_code=max(chunk, key=lambda x: x.rain_mm).wmo_code,
                temp_max_c=max(p.temp_c for p in chunk),
                temp_min_c=min(p.temp_c for p in chunk),
                cloud_pct=round(sum(p.cloud_pct for p in chunk) / len(chunk), 0),
                precip_mm=round(sum(p.rain_mm for p in chunk), 1),
                precip_prob_pct=max(p.precip_prob_pct for p in chunk),
                wind_max_kmh=max(p.wind_kmh for p in chunk),
                gust_max_kmh=max(p.gust_kmh for p in chunk),
                wind_dir_deg=chunk[min(12, len(chunk) - 1)].wind_dir_deg,
                sunrise="07:32",
                sunset="16:18",
            )
        )

    outlook = [
        SpaceWeatherOutlookDay(
            date_str=(dt0 + timedelta(days=i + 1)).strftime("%Y-%m-%d"),
            r_minor_prob=15,
            r_major_prob=1,
            s_prob=1,
            g_scale=0,
            g_text="none",
        )
        for i in range(3)
    ]
    space = SpaceWeatherData(
        updated_utc=dt0.strftime("%Y-%m-%d %H:%MZ"),
        r_scale=0,
        r_text="none",
        s_scale=0,
        s_text="none",
        g_scale=0,
        g_text="none",
        kp_index=2.3,
        kp_max_24h=3.0,
        solar_wind_km_s=365,
        bt_nt=6.2,
        bz_nt=-1.8,
        xray_class="B6.2",
        aurora_lat_deg=aurora_min_lat(2.3),
        outlook_days=outlook,
    )
    alerts = [
        StormAlert(
            id="offline-atlantic",
            title="North Atlantic Gale Watch",
            severity="moderate",
            category="wind",
            lat=54.0,
            lng=-15.0,
            location_name="North Atlantic",
            hour_index=12,
            summary="Offline forecast preview · gusts ~62 km/h expected",
            source="Offline Preview",
        )
    ]
    return WeatherBundle(
        location=base_loc,
        timezone_name="UTC",
        utc_offset_sec=0,
        fetched_utc=dt0.strftime("%Y-%m-%d %H:%MZ"),
        hourly=hourly,
        daily=daily,
        alerts=alerts,
        space=space,
        grid=GlobalGridData(
            lats=lats,
            lngs=lngs,
            hours_utc=hours_utc,
            temp=g_temp,
            cloud=g_cloud,
            rain=g_rain,
            wind_spd=g_wspd,
            wind_dir=g_wdir,
            gust=g_gust,
            wmo=g_wmo,
        ),
        is_offline_fallback=True,
    )

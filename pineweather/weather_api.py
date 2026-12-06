"""Async/threaded weather, global grid, storm alert, and NOAA SWPC space-weather clients."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    DEFAULT_GRID_LATS,
    DEFAULT_GRID_LNGS,
    WORLD_CITIES,
    DailyForecast,
    GlobalGridData,
    HourlyPoint,
    SavedLocation,
    SpaceWeatherData,
    SpaceWeatherOutlookDay,
    StormAlert,
    WeatherBundle,
    aurora_min_lat,
    build_fallback_bundle,
    load_cached_bundle,
    save_cached_bundle,
)

_UA = "PineWeather/1.0 (PinePhonePro; Linux Mobile)"


def _get_json(url: str, timeout: float = 12.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(round(float(val))) if val is not None else default
    except (TypeError, ValueError):
        return default


def _parse_iso_utc(s: str) -> Optional[datetime]:
    if not s:
        return None
    clean = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_location_forecast(
    data: Dict[str, Any],
    loc: SavedLocation,
    now_utc: Optional[datetime] = None,
) -> Tuple[str, int, List[HourlyPoint], List[DailyForecast]]:
    """Parse an Open-Meteo location JSON payload into 72h HourlyPoint list and DailyForecast list."""
    cur_utc = (now_utc or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    if cur_utc.tzinfo is None:
        cur_utc = cur_utc.replace(tzinfo=timezone.utc)

    tz_name = str(data.get("timezone") or "UTC")
    utc_offset = _safe_int(data.get("utc_offset_seconds"), 0)
    h = data.get("hourly") or {}
    times: List[str] = list(h.get("time") or [])

    start_idx = 0
    best_diff = float("inf")
    for idx, t_str in enumerate(times):
        dt = _parse_iso_utc(t_str)
        if dt is None:
            continue
        diff = abs((dt - cur_utc).total_seconds())
        if diff < best_diff:
            best_diff = diff
            start_idx = idx

    end_idx = min(len(times), start_idx + 72)
    temps = h.get("temperature_2m") or []
    feels = h.get("apparent_temperature") or []
    clouds = h.get("cloud_cover") or []
    precip = h.get("precipitation") or []
    rain = h.get("rain") or []
    pprob = h.get("precipitation_probability") or []
    wspd = h.get("wind_speed_10m") or []
    wdir = h.get("wind_direction_10m") or []
    gusts = h.get("wind_gusts_10m") or []
    wmos = h.get("weather_code") or []
    rh = h.get("relative_humidity_2m") or []
    press = h.get("surface_pressure") or []
    uv = h.get("uv_index") or []
    is_days = h.get("is_day") or []

    hourly: List[HourlyPoint] = []
    day_clouds: Dict[str, List[float]] = {}
    for i in range(start_idx, end_idx):
        dt = _parse_iso_utc(times[i]) or (cur_utc + timedelta(hours=i - start_idx))
        date_utc = dt.strftime("%Y-%m-%d")
        local_dt = dt + timedelta(seconds=utc_offset)
        date_local = local_dt.strftime("%Y-%m-%d")
        cld = _safe_float(clouds[i] if i < len(clouds) else 0.0)
        day_clouds.setdefault(date_local, []).append(cld)
        day_clouds.setdefault(date_utc, []).append(cld)
        pr_val = _safe_float(precip[i] if i < len(precip) else 0.0)
        rn_val = _safe_float(rain[i] if i < len(rain) else pr_val)
        hourly.append(
            HourlyPoint(
                time_utc=dt.strftime("%Y-%m-%dT%H:%M"),
                epoch_sec=int(dt.timestamp()),
                temp_c=round(_safe_float(temps[i] if i < len(temps) else 15.0), 1),
                feels_c=round(_safe_float(feels[i] if i < len(feels) else (temps[i] if i < len(temps) else 15.0)), 1),
                cloud_pct=round(cld, 0),
                rain_mm=round(max(pr_val, rn_val), 2),
                precip_prob_pct=_safe_int(pprob[i] if i < len(pprob) else 0),
                wind_kmh=round(_safe_float(wspd[i] if i < len(wspd) else 0.0), 1),
                wind_dir_deg=round(_safe_float(wdir[i] if i < len(wdir) else 0.0) % 360.0, 0),
                gust_kmh=round(_safe_float(gusts[i] if i < len(gusts) else 0.0), 1),
                wmo_code=_safe_int(wmos[i] if i < len(wmos) else 0),
                humidity_pct=_safe_int(rh[i] if i < len(rh) else 65),
                pressure_hpa=round(_safe_float(press[i] if i < len(press) else 1013.0), 1),
                uv_index=round(_safe_float(uv[i] if i < len(uv) else 0.0), 1),
                is_day=bool(_safe_int(is_days[i] if i < len(is_days) else 1, 1)),
            )
        )

    d = data.get("daily") or {}
    d_dates: List[str] = list(d.get("time") or [])
    d_wmo = d.get("weather_code") or []
    d_tmax = d.get("temperature_2m_max") or []
    d_tmin = d.get("temperature_2m_min") or []
    d_psum = d.get("precipitation_sum") or []
    d_pprob = d.get("precipitation_probability_max") or []
    d_wmax = d.get("wind_speed_10m_max") or []
    d_gmax = d.get("wind_gusts_10m_max") or []
    d_wdir = d.get("wind_direction_10m_dominant") or []
    d_sr = d.get("sunrise") or []
    d_ss = d.get("sunset") or []

    daily: List[DailyForecast] = []
    for j, d_str in enumerate(d_dates[:4]):
        c_list = day_clouds.get(d_str) or [50.0]
        sr_raw = str(d_sr[j] if j < len(d_sr) else "")
        ss_raw = str(d_ss[j] if j < len(d_ss) else "")
        sr = sr_raw.split("T")[-1][:5] if "T" in sr_raw else sr_raw[:5]
        ss = ss_raw.split("T")[-1][:5] if "T" in ss_raw else ss_raw[:5]
        daily.append(
            DailyForecast(
                date_str=str(d_str),
                wmo_code=_safe_int(d_wmo[j] if j < len(d_wmo) else 0),
                temp_max_c=round(_safe_float(d_tmax[j] if j < len(d_tmax) else 20.0), 1),
                temp_min_c=round(_safe_float(d_tmin[j] if j < len(d_tmin) else 10.0), 1),
                cloud_pct=round(sum(c_list) / len(c_list), 0),
                precip_mm=round(_safe_float(d_psum[j] if j < len(d_psum) else 0.0), 1),
                precip_prob_pct=_safe_int(d_pprob[j] if j < len(d_pprob) else 0),
                wind_max_kmh=round(_safe_float(d_wmax[j] if j < len(d_wmax) else 0.0), 1),
                gust_max_kmh=round(_safe_float(d_gmax[j] if j < len(d_gmax) else 0.0), 1),
                wind_dir_deg=round(_safe_float(d_wdir[j] if j < len(d_wdir) else 0.0) % 360.0, 0),
                sunrise=sr,
                sunset=ss,
            )
        )
    return tz_name, utc_offset, hourly, daily


def fetch_location_forecast(loc: SavedLocation) -> Tuple[str, int, List[HourlyPoint], List[DailyForecast]]:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={loc.lat:.4f}&longitude={loc.lng:.4f}"
        "&hourly=temperature_2m,apparent_temperature,cloud_cover,precipitation,rain,"
        "precipitation_probability,wind_speed_10m,wind_direction_10m,wind_gusts_10m,"
        "weather_code,relative_humidity_2m,surface_pressure,uv_index,is_day"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
        "precipitation_probability_max,wind_speed_10m_max,wind_gusts_10m_max,"
        "wind_direction_10m_dominant,sunrise,sunset"
        "&forecast_days=4&timezone=UTC"
    )
    data = _get_json(url, timeout=12.0)
    # Use coordinate-estimated offset when timezone=UTC so local hour display makes sense
    tz_name, utc_off, hourly, daily = parse_location_forecast(data, loc)
    if utc_off == 0 and abs(loc.lng) >= 7.5:
        utc_off = int(round(loc.lng / 15.0) * 3600)
    return tz_name, utc_off, hourly, daily


def parse_global_grid(
    payload: List[Dict[str, Any]],
    lats: Tuple[float, ...] = DEFAULT_GRID_LATS,
    lngs: Tuple[float, ...] = DEFAULT_GRID_LNGS,
    now_utc: Optional[datetime] = None,
) -> Optional[GlobalGridData]:
    """Parse an Open-Meteo multi-coordinate batch response into GlobalGridData."""
    expected = len(lats) * len(lngs)
    if not isinstance(payload, list) or len(payload) < expected:
        return None

    cur_utc = (now_utc or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    if cur_utc.tzinfo is None:
        cur_utc = cur_utc.replace(tzinfo=timezone.utc)

    first_times: List[str] = list((payload[0].get("hourly") or {}).get("time") or [])
    if not first_times:
        return None

    start_idx = 0
    best_diff = float("inf")
    for idx, ts in enumerate(first_times):
        dt = _parse_iso_utc(ts)
        if dt is None:
            continue
        diff = abs((dt - cur_utc).total_seconds())
        if diff < best_diff:
            best_diff = diff
            start_idx = idx

    n_hours = min(72, len(first_times) - start_idx)
    if n_hours <= 0:
        return None

    hours_utc = [first_times[start_idx + h] for h in range(n_hours)]
    temp = [[0.0] * expected for _ in range(n_hours)]
    cloud = [[0.0] * expected for _ in range(n_hours)]
    rain = [[0.0] * expected for _ in range(n_hours)]
    wspd = [[0.0] * expected for _ in range(n_hours)]
    wdir = [[0.0] * expected for _ in range(n_hours)]
    gust = [[0.0] * expected for _ in range(n_hours)]
    wmo = [[0] * expected for _ in range(n_hours)]

    for cell_i in range(expected):
        hobj = (payload[cell_i] or {}).get("hourly") or {}
        ts_arr = hobj.get("temperature_2m") or []
        cl_arr = hobj.get("cloud_cover") or []
        rn_arr = hobj.get("precipitation") or []
        ws_arr = hobj.get("wind_speed_10m") or []
        wd_arr = hobj.get("wind_direction_10m") or []
        gs_arr = hobj.get("wind_gusts_10m") or []
        wm_arr = hobj.get("weather_code") or []
        for h_i in range(n_hours):
            src = start_idx + h_i
            temp[h_i][cell_i] = round(_safe_float(ts_arr[src] if src < len(ts_arr) else 15.0), 1)
            cloud[h_i][cell_i] = round(_safe_float(cl_arr[src] if src < len(cl_arr) else 0.0), 0)
            rain[h_i][cell_i] = round(_safe_float(rn_arr[src] if src < len(rn_arr) else 0.0), 2)
            wspd[h_i][cell_i] = round(_safe_float(ws_arr[src] if src < len(ws_arr) else 0.0), 1)
            wdir[h_i][cell_i] = round(_safe_float(wd_arr[src] if src < len(wd_arr) else 0.0) % 360.0, 0)
            gust[h_i][cell_i] = round(_safe_float(gs_arr[src] if src < len(gs_arr) else 0.0), 1)
            wmo[h_i][cell_i] = _safe_int(wm_arr[src] if src < len(wm_arr) else 0)

    return GlobalGridData(
        lats=list(lats),
        lngs=list(lngs),
        hours_utc=hours_utc,
        temp=temp,
        cloud=cloud,
        rain=rain,
        wind_spd=wspd,
        wind_dir=wdir,
        gust=gust,
        wmo=wmo,
    )


def fetch_global_grid() -> Optional[GlobalGridData]:
    pts = [(la, lo) for la in DEFAULT_GRID_LATS for lo in DEFAULT_GRID_LNGS]
    lats_s = ",".join(f"{p[0]:.1f}" for p in pts)
    lngs_s = ",".join(f"{p[1]:.1f}" for p in pts)
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lats_s}&longitude={lngs_s}"
        "&hourly=temperature_2m,cloud_cover,precipitation,wind_speed_10m,wind_direction_10m,wind_gusts_10m,weather_code"
        "&forecast_days=4&timezone=UTC"
    )
    payload = _get_json(url, timeout=14.0)
    return parse_global_grid(payload)


def parse_space_weather(
    scales: Optional[Dict[str, Any]],
    kp_rows: Optional[List[Dict[str, Any]]],
    wind_rows: Optional[List[Dict[str, Any]]],
    mag_rows: Optional[List[Dict[str, Any]]],
    flare_rows: Optional[List[Dict[str, Any]]],
) -> SpaceWeatherData:
    """Parse NOAA SWPC JSON feeds into SpaceWeatherData."""
    cur = (scales or {}).get("0") or {}
    r_obj = cur.get("R") or {}
    s_obj = cur.get("S") or {}
    g_obj = cur.get("G") or {}

    updated = ""
    if cur.get("DateStamp") and cur.get("TimeStamp"):
        updated = f"{cur['DateStamp']} {str(cur['TimeStamp'])[:5]}Z"

    outlook: List[SpaceWeatherOutlookDay] = []
    for k in ("1", "2", "3"):
        d = (scales or {}).get(k)
        if not isinstance(d, dict):
            continue
        dr = d.get("R") or {}
        ds = d.get("S") or {}
        dg = d.get("G") or {}
        outlook.append(
            SpaceWeatherOutlookDay(
                date_str=str(d.get("DateStamp") or f"Day +{k}"),
                r_minor_prob=_safe_int(dr.get("MinorProb"), 0),
                r_major_prob=_safe_int(dr.get("MajorProb"), 0),
                s_prob=_safe_int(ds.get("Prob"), 0),
                g_scale=_safe_int(dg.get("Scale"), 0),
                g_text=str(dg.get("Text") or "none"),
            )
        )

    kp_now = 1.7
    kp_max = 2.0
    if isinstance(kp_rows, list) and kp_rows:
        valid_kp = [_safe_float(r.get("Kp"), -1.0) for r in kp_rows[-8:] if isinstance(r, dict)]
        valid_kp = [v for v in valid_kp if v >= 0.0]
        if valid_kp:
            kp_now = round(valid_kp[-1], 1)
            kp_max = round(max(valid_kp), 1)

    sw_speed = 350
    if isinstance(wind_rows, list) and wind_rows and isinstance(wind_rows[0], dict):
        sw_speed = _safe_int(wind_rows[0].get("proton_speed"), 350)

    bt_val, bz_val = 5.0, -1.0
    if isinstance(mag_rows, list) and mag_rows and isinstance(mag_rows[0], dict):
        bt_val = round(_safe_float(mag_rows[0].get("bt"), 5.0), 1)
        bz_val = round(_safe_float(mag_rows[0].get("bz_gsm"), -1.0), 1)

    xray = "B1.0"
    if isinstance(flare_rows, list) and flare_rows and isinstance(flare_rows[0], dict):
        xray = str(flare_rows[0].get("max_class") or flare_rows[0].get("current_class") or "B1.0")

    return SpaceWeatherData(
        updated_utc=updated or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ"),
        r_scale=_safe_int(r_obj.get("Scale"), 0),
        r_text=str(r_obj.get("Text") or "none"),
        s_scale=_safe_int(s_obj.get("Scale"), 0),
        s_text=str(s_obj.get("Text") or "none"),
        g_scale=_safe_int(g_obj.get("Scale"), 0),
        g_text=str(g_obj.get("Text") or "none"),
        kp_index=kp_now,
        kp_max_24h=kp_max,
        solar_wind_km_s=sw_speed,
        bt_nt=bt_val,
        bz_nt=bz_val,
        xray_class=xray,
        aurora_lat_deg=aurora_min_lat(kp_now),
        outlook_days=outlook,
    )


def fetch_space_weather() -> SpaceWeatherData:
    urls = {
        "scales": "https://services.swpc.noaa.gov/products/noaa-scales.json",
        "kp": "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json",
        "wind": "https://services.swpc.noaa.gov/products/summary/solar-wind-speed.json",
        "mag": "https://services.swpc.noaa.gov/products/summary/solar-wind-mag-field.json",
        "flares": "https://services.swpc.noaa.gov/json/goes/primary/xray-flares-latest.json",
    }
    res: Dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {k: ex.submit(_get_json, u, 8.0) for k, u in urls.items()}
        for k, f in futs.items():
            try:
                res[k] = f.result()
            except Exception:
                res[k] = None
    return parse_space_weather(
        res.get("scales"),
        res.get("kp"),
        res.get("wind"),
        res.get("mag"),
        res.get("flares"),
    )


def parse_gdacs_alerts(
    payload: Optional[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
) -> List[StormAlert]:
    """Extract only currently active or very recent (< 7 days) GDACS cyclone/flood alerts."""
    if not isinstance(payload, dict):
        return []
    cur = now_utc or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    cutoff = cur - timedelta(days=7)

    out: List[StormAlert] = []
    for feat in payload.get("features") or []:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
            continue
        is_curr = str(props.get("iscurrent", "")).lower() == "true"
        todate = _parse_iso_utc(str(props.get("todate") or ""))
        if not is_curr and (todate is None or todate < cutoff):
            continue
        lvl = str(props.get("alertlevel") or "Orange").lower()
        severity = "extreme" if lvl == "red" else ("severe" if lvl == "orange" else "moderate")
        etype = str(props.get("eventtype") or "TC")
        cat = "cyclone" if etype == "TC" else "flood"
        lng, lat = _safe_float(coords[0]), _safe_float(coords[1])
        country = str(props.get("country") or "Oceanic").strip()
        title = str(props.get("name") or f"GDACS {etype} Alert")
        out.append(
            StormAlert(
                id=f"gdacs-{props.get('eventid', len(out))}",
                title=title,
                severity=severity,
                category=cat,
                lat=lat,
                lng=lng,
                location_name=country or title,
                hour_index=0,
                summary=str(props.get("htmldescription") or f"{lvl.title()} {cat} watch in {country}"),
                source="GDACS",
            )
        )
    return out[:6]


def fetch_gdacs_alerts() -> List[StormAlert]:
    try:
        data = _get_json(
            "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?eventlist=TC,FL",
            timeout=9.0,
        )
        return parse_gdacs_alerts(data)
    except Exception:
        return []


def derive_storm_alerts(
    hourly: List[HourlyPoint],
    loc: SavedLocation,
    grid: Optional[GlobalGridData],
    gdacs: Optional[List[StormAlert]] = None,
) -> List[StormAlert]:
    """Detect local severe weather across 72h plus strongest global storms across the grid."""
    alerts: List[StormAlert] = []
    if gdacs:
        alerts.extend(gdacs)

    # 1. Local severe thresholds across next 72 hours
    peak_thunder = None
    peak_wind = None
    peak_rain = None
    peak_temp = None
    min_temp = None
    for idx, p in enumerate(hourly):
        if p.wmo_code in (82, 95, 96, 99) and (peak_thunder is None or p.rain_mm > peak_thunder[1].rain_mm):
            peak_thunder = (idx, p)
        if p.gust_kmh >= 58.0 and (peak_wind is None or p.gust_kmh > peak_wind[1].gust_kmh):
            peak_wind = (idx, p)
        if p.rain_mm >= 6.0 and (peak_rain is None or p.rain_mm > peak_rain[1].rain_mm):
            peak_rain = (idx, p)
        if p.temp_c >= 38.0 and (peak_temp is None or p.temp_c > peak_temp[1].temp_c):
            peak_temp = (idx, p)
        if p.temp_c <= -18.0 and (min_temp is None or p.temp_c < min_temp[1].temp_c):
            min_temp = (idx, p)

    if peak_thunder:
        idx, p = peak_thunder
        alerts.append(
            StormAlert(
                id="local-thunder",
                title=f"Thunderstorm Watch · {loc.name}",
                severity="severe" if p.wmo_code >= 95 else "moderate",
                category="thunderstorm",
                lat=loc.lat,
                lng=loc.lng,
                location_name=loc.name,
                hour_index=idx,
                summary=f"+{idx}h · Gusts {round(p.gust_kmh)} km/h, rain {p.rain_mm:.1f} mm/h",
                source="Open-Meteo",
            )
        )
    if peak_wind:
        idx, p = peak_wind
        alerts.append(
            StormAlert(
                id="local-wind",
                title=f"High Wind Advisory · {loc.name}",
                severity="severe" if p.gust_kmh >= 85.0 else "moderate",
                category="wind",
                lat=loc.lat,
                lng=loc.lng,
                location_name=loc.name,
                hour_index=idx,
                summary=f"+{idx}h · Peak gusts {round(p.gust_kmh)} km/h (sustained {round(p.wind_kmh)} km/h)",
                source="Open-Meteo",
            )
        )
    if peak_rain and not peak_thunder:
        idx, p = peak_rain
        alerts.append(
            StormAlert(
                id="local-rain",
                title=f"Heavy Rain Alert · {loc.name}",
                severity="severe" if p.rain_mm >= 14.0 else "moderate",
                category="rain",
                lat=loc.lat,
                lng=loc.lng,
                location_name=loc.name,
                hour_index=idx,
                summary=f"+{idx}h · Intense rainfall {p.rain_mm:.1f} mm/h",
                source="Open-Meteo",
            )
        )
    if peak_temp:
        idx, p = peak_temp
        alerts.append(
            StormAlert(
                id="local-heat",
                title=f"Extreme Heat Warning · {loc.name}",
                severity="severe",
                category="heat",
                lat=loc.lat,
                lng=loc.lng,
                location_name=loc.name,
                hour_index=idx,
                summary=f"+{idx}h · Temperature reaching {p.temp_c:.0f}°C",
                source="Open-Meteo",
            )
        )
    if min_temp:
        idx, p = min_temp
        alerts.append(
            StormAlert(
                id="local-cold",
                title=f"Extreme Freeze Warning · {loc.name}",
                severity="severe",
                category="cold",
                lat=loc.lat,
                lng=loc.lng,
                location_name=loc.name,
                hour_index=idx,
                summary=f"+{idx}h · Temperature dropping to {p.temp_c:.0f}°C",
                source="Open-Meteo",
            )
        )

    # 2. Global severe weather hot-spots from the 84-point grid across next 24h
    if grid and grid.rain and grid.gust:
        candidates: List[Tuple[float, StormAlert]] = []
        n_lng = len(grid.lngs)
        scan_hours = min(24, len(grid.temp))
        for cell_idx in range(len(grid.lats) * n_lng):
            la = grid.lats[cell_idx // n_lng]
            lo = grid.lngs[cell_idx % n_lng]
            if abs(la - loc.lat) < 8.0 and abs(lo - loc.lng) < 12.0:
                continue
            best_h = 0
            best_score = 0.0
            best_cat = "wind"
            best_desc = ""
            for h_i in range(scan_hours):
                rn = grid.rain[h_i][cell_idx]
                gs = grid.gust[h_i][cell_idx]
                wmo = grid.wmo[h_i][cell_idx]
                score = rn * 4.5 + max(0.0, gs - 55.0) * 0.9 + (25.0 if wmo >= 95 else 0.0)
                if score > best_score and (wmo >= 95 or rn >= 6.5 or gs >= 72.0):
                    best_score = score
                    best_h = h_i
                    if wmo >= 95:
                        best_cat = "thunderstorm"
                        best_desc = f"Severe storm cell · rain {rn:.1f} mm/h, gusts {round(gs)} km/h"
                    elif rn >= 6.5:
                        best_cat = "rain"
                        best_desc = f"Heavy downpour · {rn:.1f} mm/h (+{h_i}h)"
                    else:
                        best_cat = "wind"
                        best_desc = f"Strong gale · gusts {round(gs)} km/h (+{h_i}h)"
            if best_score > 0.0:
                region = f"{abs(la):.0f}°{'N' if la >= 0 else 'S'}, {abs(lo):.0f}°{'E' if lo >= 0 else 'W'}"
                sev = "extreme" if best_score >= 48.0 else "severe"
                candidates.append(
                    (
                        best_score,
                        StormAlert(
                            id=f"grid-{cell_idx}",
                            title=f"Global {best_cat.title()} System",
                            severity=sev,
                            category=best_cat,
                            lat=la,
                            lng=lo,
                            location_name=region,
                            hour_index=best_h,
                            summary=best_desc,
                            source="Global Grid",
                        ),
                    )
                )
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        for _, al in candidates[:4]:
            alerts.append(al)

    return alerts


def search_locations(query: str) -> List[SavedLocation]:
    """Search global cities via Open-Meteo geocoding with offline catalog fallback."""
    q = query.strip()
    if not q:
        return [SavedLocation(c[0], c[1], c[2], c[3], c[4]) for c in WORLD_CITIES[:10]]
    results: List[SavedLocation] = []
    try:
        encoded = urllib.parse.quote(q)
        url = f"https://geocoding-api.open-meteo.com/v1/search?name={encoded}&count=8&language=en&format=json"
        data = _get_json(url, timeout=6.0)
        for item in data.get("results") or []:
            results.append(
                SavedLocation(
                    name=str(item.get("name", q)),
                    country=str(item.get("country") or item.get("admin1") or ""),
                    lat=float(item.get("latitude", 0.0)),
                    lng=float(item.get("longitude", 0.0)),
                    tz=str(item.get("timezone") or "auto"),
                )
            )
    except Exception:
        pass
    if results:
        return results
    ql = q.lower()
    return [
        SavedLocation(c[0], c[1], c[2], c[3], c[4])
        for c in WORLD_CITIES
        if ql in c[0].lower() or ql in c[1].lower()
    ]


def fetch_all_weather(loc: SavedLocation) -> WeatherBundle:
    """Fetch location forecast, global grid, NOAA space weather, and GDACS concurrently."""
    cached = load_cached_bundle()
    fallback = build_fallback_bundle(loc)

    tz_name = fallback.timezone_name
    utc_off = int(round(loc.lng / 15.0) * 3600)
    hourly = fallback.hourly
    daily = fallback.daily
    grid = fallback.grid
    space = fallback.space
    gdacs: List[StormAlert] = []
    got_live = False

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_loc = ex.submit(fetch_location_forecast, loc)
        f_grid = ex.submit(fetch_global_grid)
        f_space = ex.submit(fetch_space_weather)
        f_gdacs = ex.submit(fetch_gdacs_alerts)

        try:
            tz_name, utc_off, hourly, daily = f_loc.result()
            got_live = True
        except Exception:
            if cached and abs(cached.location.lat - loc.lat) < 0.2 and abs(cached.location.lng - loc.lng) < 0.2:
                tz_name, utc_off, hourly, daily = cached.timezone_name, cached.utc_offset_sec, cached.hourly, cached.daily

        try:
            g_res = f_grid.result()
            if g_res is not None:
                grid = g_res
                got_live = True
        except Exception:
            if cached and cached.grid is not None:
                grid = cached.grid

        try:
            space = f_space.result()
            got_live = True
        except Exception:
            if cached and cached.space is not None:
                space = cached.space

        try:
            gdacs = f_gdacs.result()
        except Exception:
            gdacs = []

    alerts = derive_storm_alerts(hourly, loc, grid, gdacs=gdacs)
    bundle = WeatherBundle(
        location=loc,
        timezone_name=tz_name,
        utc_offset_sec=utc_off,
        fetched_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ"),
        hourly=hourly,
        daily=daily,
        alerts=alerts,
        space=space,
        grid=grid,
        is_offline_fallback=not got_live,
    )
    if got_live:
        try:
            save_cached_bundle(bundle)
        except Exception:
            pass
    return bundle

"""Pure-Python astronomical solar position & day/twilight/night calculations."""

from __future__ import annotations

import math
import zoneinfo
from datetime import datetime, timedelta, timezone
from typing import Tuple


def _normalize_deg_180(deg: float) -> float:
    return ((deg + 180.0) % 360.0) - 180.0


def subsolar_point(dt_utc: datetime) -> Tuple[float, float]:
    """Compute (lat_deg, lng_deg) of the subsolar point for a given UTC datetime."""
    if dt_utc.tzinfo is None:
        dt = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt = dt_utc.astimezone(timezone.utc)

    doy = dt.timetuple().tm_yday
    frac_hour = dt.hour + dt.minute / 60.0 + dt.second / 3600.0 + dt.microsecond / 3_600_000_000.0
    gamma = (2.0 * math.pi / 365.0) * (doy - 1 + (frac_hour - 12.0) / 24.0)

    # Equation of time (minutes) and solar declination (radians) via Spencer's Fourier approximation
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
    # Solar noon occurs around 12:00 UTC + eqtime offset -> subsolar longitude
    minutes_utc = frac_hour * 60.0
    lng_deg = _normalize_deg_180((720.0 - minutes_utc - eqtime_min) / 4.0)
    return lat_deg, lng_deg


def solar_elevation_deg(lat: float, lng: float, dt_utc: datetime) -> float:
    """Compute sun altitude above the horizon in degrees for (lat, lng) at dt_utc."""
    sun_lat, sun_lng = subsolar_point(dt_utc)
    phi1 = math.radians(lat)
    phi2 = math.radians(sun_lat)
    d_lambda = math.radians(_normalize_deg_180(lng - sun_lng))
    sin_alt = math.sin(phi1) * math.sin(phi2) + math.cos(phi1) * math.cos(phi2) * math.cos(d_lambda)
    sin_alt = max(-1.0, min(1.0, sin_alt))
    return math.degrees(math.asin(sin_alt))


def day_phase(lat: float, lng: float, dt_utc: datetime) -> str:
    """Return 'day' (>0 deg), 'twilight' (-12..0 deg), or 'night' (<-12 deg)."""
    alt = solar_elevation_deg(lat, lng, dt_utc)
    if alt > 0.0:
        return "day"
    if alt >= -12.0:
        return "twilight"
    return "night"


def sunrise_sunset(lat: float, lng: float, dt_utc: datetime, tz_name: str) -> Tuple[str, str]:
    """Compute local ('HH:MM', 'HH:MM') sunrise & sunset using NOAA 90.833 deg zenith."""
    if dt_utc.tzinfo is None:
        dt = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt = dt_utc.astimezone(timezone.utc)
    try:
        tz = zoneinfo.ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc

    local_dt = dt.astimezone(tz)
    doy = local_dt.timetuple().tm_yday
    gamma = (2.0 * math.pi / 365.0) * (doy - 1)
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

    phi = math.radians(max(-89.9, min(89.9, lat)))
    denom = math.cos(phi) * math.cos(decl_rad)
    if abs(denom) < 1e-9:
        return ("Polar Day", "—") if (lat * math.degrees(decl_rad)) >= 0 else ("Polar Night", "—")

    cos_ha = (math.cos(math.radians(90.833)) - math.sin(phi) * math.sin(decl_rad)) / denom
    if cos_ha < -1.0:
        return "Polar Day", "—"
    if cos_ha > 1.0:
        return "Polar Night", "—"

    ha_deg = math.degrees(math.acos(cos_ha))
    noon_utc_min = 720.0 - 4.0 * lng - eqtime_min
    sunrise_utc_min = noon_utc_min - 4.0 * ha_deg
    sunset_utc_min = noon_utc_min + 4.0 * ha_deg

    utc_midnight = datetime(local_dt.year, local_dt.month, local_dt.day, tzinfo=timezone.utc)
    sr_local = (utc_midnight + timedelta(minutes=sunrise_utc_min)).astimezone(tz)
    ss_local = (utc_midnight + timedelta(minutes=sunset_utc_min)).astimezone(tz)
    return sr_local.strftime("%H:%M"), ss_local.strftime("%H:%M")

"""Nominatim search, reverse geocoding, OSRM routing, offline fallback, and turn tracker."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from typing import Optional

import requests

from . import USER_AGENT
from .tiles import TileStore, bearing_degrees, haversine_meters

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/{profile}/{lon1},{lat1};{lon2},{lat2}"

MODE_SPEED_MPS = {
    "driving": 13.9,  # ~50 km/h
    "bike": 4.4,      # ~16 km/h
    "foot": 1.35,     # ~4.8 km/h
}

_LATLON_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)\s*[,;\s]\s*([-+]?\d+(?:\.\d+)?)\s*$")


@dataclass
class SearchResult:
    """Single geocoding / saved place / downloaded region result."""

    name: str
    display_name: str
    lat: float
    lon: float
    category: str = ""
    is_offline: bool = False


@dataclass
class RouteStep:
    """Turn-by-turn navigation step."""

    instruction: str
    street: str
    maneuver_type: str
    modifier: str
    distance_m: float
    duration_s: float
    lat: float
    lon: float


@dataclass
class Route:
    """Complete computed route with geometry and turn instructions."""

    mode: str
    coordinates: list[tuple[float, float]]
    steps: list[RouteStep]
    distance_m: float
    duration_s: float
    summary: str
    is_offline_direct: bool = False


def format_distance(meters: float) -> str:
    """Format distance cleanly for mobile display."""
    if meters < 0:
        meters = 0.0
    if meters < 950:
        if meters >= 100:
            rounded = int(round(meters / 10.0) * 10)
        else:
            rounded = int(round(meters))
        return f"{rounded} m"
    km = meters / 1000.0
    if km < 10.0:
        return f"{km:.1f} km"
    return f"{round(km)} km"


def format_duration(seconds: float) -> str:
    """Format duration cleanly for mobile display."""
    mins = max(1, int(round(seconds / 60.0)))
    if mins < 60:
        return f"{mins} min"
    hours = mins // 60
    rem = mins % 60
    if rem == 0:
        return f"{hours} h"
    return f"{hours} h {rem} min"


def compass_name(deg: float) -> str:
    """Convert bearing degrees into 8-point cardinal direction."""
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    idx = int(((deg + 22.5) % 360.0) // 45.0)
    return dirs[idx]


def parse_latlon_query(query: str) -> Optional[tuple[float, float]]:
    """Parse 'lat, lon' coordinate strings offline."""
    m = _LATLON_RE.match(query)
    if not m:
        return None
    lat = float(m.group(1))
    lon = float(m.group(2))
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return lat, lon
    return None


def search_places(
    query: str,
    tile_store: TileStore,
    offline_mode: bool,
    viewbox: Optional[tuple[float, float, float, float]] = None,
) -> list[SearchResult]:
    """Search coordinates, saved places, downloaded regions, and online Nominatim."""
    q = query.strip()
    if not q:
        return []

    results: list[SearchResult] = []
    q_lower = q.lower()

    parsed = parse_latlon_query(q)
    if parsed is not None:
        lat, lon = parsed
        results.append(
            SearchResult(
                name=f"{lat:.5f}, {lon:.5f}",
                display_name="Direct coordinates",
                lat=lat,
                lon=lon,
                category="coordinates",
                is_offline=True,
            )
        )

    for p in tile_store.list_saved_places():
        if q_lower in p["name"].lower() or q_lower in p.get("address", "").lower():
            results.append(
                SearchResult(
                    name=p["name"],
                    display_name=p.get("address") or f"Saved place ({p['lat']:.4f}, {p['lon']:.4f})",
                    lat=float(p["lat"]),
                    lon=float(p["lon"]),
                    category="saved",
                    is_offline=True,
                )
            )

    for reg in tile_store.list_regions():
        if q_lower in reg["name"].lower():
            c_lat = (float(reg["min_lat"]) + float(reg["max_lat"])) / 2.0
            c_lon = (float(reg["min_lon"]) + float(reg["max_lon"])) / 2.0
            results.append(
                SearchResult(
                    name=reg["name"],
                    display_name=f"Offline map region (z{reg['min_zoom']}–z{reg['max_zoom']})",
                    lat=c_lat,
                    lon=c_lon,
                    category="offline_region",
                    is_offline=True,
                )
            )

    if offline_mode:
        return results

    params: dict[str, str] = {
        "q": q,
        "format": "jsonv2",
        "limit": "6",
        "addressdetails": "1",
    }
    if viewbox is not None:
        min_lat, max_lat, min_lon, max_lon = viewbox
        params["viewbox"] = f"{min_lon},{max_lat},{max_lon},{min_lat}"

    try:
        resp = requests.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
        )
        if resp.status_code == 200:
            for item in resp.json():
                lat = float(item["lat"])
                lon = float(item["lon"])
                display = str(item.get("display_name") or "")
                short_name = str(item.get("name") or "").strip()
                if not short_name and display:
                    short_name = display.split(",")[0].strip()
                results.append(
                    SearchResult(
                        name=short_name or f"{lat:.4f}, {lon:.4f}",
                        display_name=display or f"{lat:.5f}, {lon:.5f}",
                        lat=lat,
                        lon=lon,
                        category=str(item.get("type") or item.get("category") or "place"),
                        is_offline=False,
                    )
                )
    except Exception:
        pass

    return results


def reverse_geocode(lat: float, lon: float, offline_mode: bool) -> str:
    """Resolve coordinates into a short human-readable place name when online."""
    fallback = f"{lat:.5f}, {lon:.5f}"
    if offline_mode:
        return fallback
    try:
        resp = requests.get(
            NOMINATIM_REVERSE_URL,
            params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": "16"},
            headers={"User-Agent": USER_AGENT},
            timeout=8.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            name = str(data.get("name") or "").strip()
            addr = data.get("address") or {}
            road = str(addr.get("road") or "").strip()
            locality = str(
                addr.get("city")
                or addr.get("town")
                or addr.get("village")
                or addr.get("suburb")
                or addr.get("county")
                or ""
            ).strip()
            parts = [p for p in (name or road, locality) if p]
            if parts:
                return ", ".join(dict.fromkeys(parts))
            display = str(data.get("display_name") or "").strip()
            if display:
                return ", ".join(display.split(",")[:2]).strip()
    except Exception:
        pass
    return fallback


def _format_maneuver(mtype: str, modifier: str, street: str) -> str:
    """Turn OSRM maneuver fields into clear spoken/banner instructions."""
    street_part = f" onto {street}" if street else ""
    mod = modifier.replace("_", " ").strip()
    if mtype == "depart":
        dir_txt = f" {mod}" if mod else ""
        return f"Head{dir_txt}{street_part}".strip()
    if mtype == "arrive":
        return "Arrive at destination"
    if mtype == "turn":
        return f"Turn {mod or 'ahead'}{street_part}".strip()
    if mtype == "new name":
        return f"Continue{street_part}".strip()
    if mtype == "continue":
        return f"Continue straight{street_part}".strip()
    if mtype in ("roundabout", "rotary"):
        return f"Enter roundabout{street_part}".strip()
    if mtype == "exit roundabout":
        return f"Exit roundabout{street_part}".strip()
    if mtype == "fork":
        return f"Keep {mod or 'straight'} at fork{street_part}".strip()
    if mtype == "merge":
        return f"Merge {mod or ''}{street_part}".strip()
    if mtype in ("on ramp", "off ramp"):
        label = "Take ramp" if mtype == "on ramp" else "Take exit"
        return f"{label} {mod}{street_part}".replace("  ", " ").strip()
    if mtype == "end of road":
        return f"At end of road, turn {mod or 'ahead'}{street_part}".strip()
    if mod:
        return f"{mtype.capitalize()} {mod}{street_part}".strip()
    return f"{mtype.capitalize()}{street_part}".strip()


def _route_to_json(route: Route) -> str:
    payload = {
        "mode": route.mode,
        "coordinates": route.coordinates,
        "steps": [asdict(s) for s in route.steps],
        "distance_m": route.distance_m,
        "duration_s": route.duration_s,
        "summary": route.summary,
        "is_offline_direct": route.is_offline_direct,
    }
    return json.dumps(payload)


def _route_from_json(raw: str) -> Route:
    data = json.loads(raw)
    return Route(
        mode=str(data["mode"]),
        coordinates=[(float(lat), float(lon)) for lat, lon in data["coordinates"]],
        steps=[RouteStep(**s) for s in data["steps"]],
        distance_m=float(data["distance_m"]),
        duration_s=float(data["duration_s"]),
        summary=str(data.get("summary") or ""),
        is_offline_direct=bool(data.get("is_offline_direct", False)),
    )


def build_offline_direct_route(
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    mode: str,
) -> Route:
    """Compute direct compass-bearing fallback route when offline without a cached OSRM route."""
    dist = haversine_meters(start_lat, start_lon, end_lat, end_lon)
    brg = bearing_degrees(start_lat, start_lon, end_lat, end_lon)
    speed = MODE_SPEED_MPS.get(mode, MODE_SPEED_MPS["driving"])
    dur = dist / speed if speed > 0 else 0.0
    card = compass_name(brg)

    steps = [
        RouteStep(
            instruction=f"Head {card} ({round(brg)}°) — Offline direct",
            street="Direct bearing",
            maneuver_type="depart",
            modifier=card.lower(),
            distance_m=dist,
            duration_s=dur,
            lat=start_lat,
            lon=start_lon,
        ),
        RouteStep(
            instruction="Arrive at destination",
            street="",
            maneuver_type="arrive",
            modifier="",
            distance_m=0.0,
            duration_s=0.0,
            lat=end_lat,
            lon=end_lon,
        ),
    ]
    return Route(
        mode=mode,
        coordinates=[(start_lat, start_lon), (end_lat, end_lon)],
        steps=steps,
        distance_m=dist,
        duration_s=dur,
        summary="Offline direct route",
        is_offline_direct=True,
    )


def compute_route(
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    mode: str,
    tile_store: TileStore,
    offline_mode: bool,
    dest_name: str = "",
) -> Route:
    """Fetch OSRM turn-by-turn route online (and cache it), or use cached/direct route offline."""
    profile = mode if mode in ("driving", "bike", "foot") else "driving"

    if not offline_mode:
        url = OSRM_ROUTE_URL.format(
            profile=profile,
            lon1=f"{start_lon:.6f}",
            lat1=f"{start_lat:.6f}",
            lon2=f"{end_lon:.6f}",
            lat2=f"{end_lat:.6f}",
        )
        try:
            resp = requests.get(
                url,
                params={
                    "overview": "full",
                    "geometries": "geojson",
                    "steps": "true",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=12.0,
            )
            if resp.status_code == 200:
                payload = resp.json()
                routes = payload.get("routes") or []
                if payload.get("code") == "Ok" and routes:
                    r0 = routes[0]
                    coords_raw = r0["geometry"]["coordinates"]
                    coords = [(float(lat), float(lon)) for lon, lat in coords_raw]
                    steps: list[RouteStep] = []
                    for leg in r0.get("legs") or []:
                        for st in leg.get("steps") or []:
                            man = st.get("maneuver") or {}
                            loc = man.get("location") or [start_lon, start_lat]
                            street = str(st.get("name") or "").strip()
                            mtype = str(man.get("type") or "continue")
                            modifier = str(man.get("modifier") or "")
                            steps.append(
                                RouteStep(
                                    instruction=_format_maneuver(mtype, modifier, street),
                                    street=street,
                                    maneuver_type=mtype,
                                    modifier=modifier,
                                    distance_m=float(st.get("distance") or 0.0),
                                    duration_s=float(st.get("duration") or 0.0),
                                    lat=float(loc[1]),
                                    lon=float(loc[0]),
                                )
                            )
                    summary = ""
                    legs = r0.get("legs") or []
                    if legs and legs[0].get("summary"):
                        summary = str(legs[0]["summary"])
                    route = Route(
                        mode=profile,
                        coordinates=coords,
                        steps=steps,
                        distance_m=float(r0.get("distance") or 0.0),
                        duration_s=float(r0.get("duration") or 0.0),
                        summary=summary,
                        is_offline_direct=False,
                    )
                    tile_store.save_route(
                        name=dest_name or summary or f"{end_lat:.4f}, {end_lon:.4f}",
                        mode=profile,
                        start_lat=start_lat,
                        start_lon=start_lon,
                        end_lat=end_lat,
                        end_lon=end_lon,
                        distance_m=route.distance_m,
                        duration_s=route.duration_s,
                        route_json=_route_to_json(route),
                    )
                    return route
        except Exception:
            pass

    cached = tile_store.find_cached_route(start_lat, start_lon, end_lat, end_lon, profile)
    if cached is not None:
        try:
            return _route_from_json(cached["route_json"])
        except Exception:
            pass

    return build_offline_direct_route(start_lat, start_lon, end_lat, end_lon, profile)


@dataclass
class NavigationProgress:
    """Live navigation state evaluated from a GPS fix along the active route."""

    step_index: int
    current_step: RouteStep
    next_step: Optional[RouteStep]
    distance_to_maneuver_m: float
    remaining_distance_m: float
    remaining_duration_s: float
    off_route: bool
    arrived: bool


class NavigationTracker:
    """Tracks GPS progress along an active Route and advances turn steps automatically."""

    ARRIVAL_THRESHOLD_M = 25.0
    MANEUVER_ADVANCE_M = 30.0
    OFF_ROUTE_THRESHOLD_M = 80.0

    def __init__(self, route: Route) -> None:
        self.route = route
        self.step_index: int = 0
        self._last_dist_to_target: Optional[float] = None

    def update(self, lat: float, lon: float) -> NavigationProgress:
        steps = self.route.steps
        if not steps:
            dummy = RouteStep("Proceed to destination", "", "depart", "", 0.0, 0.0, lat, lon)
            return NavigationProgress(0, dummy, None, 0.0, 0.0, 0.0, False, False)

        dest_lat, dest_lon = self.route.coordinates[-1]
        dist_to_dest = haversine_meters(lat, lon, dest_lat, dest_lon)
        arrived = dist_to_dest <= self.ARRIVAL_THRESHOLD_M

        if arrived:
            self.step_index = len(steps) - 1
        elif self.step_index < len(steps) - 1:
            # Advance when close to the upcoming maneuver waypoint (step_index + 1)
            nxt = steps[self.step_index + 1]
            dist_to_nxt = haversine_meters(lat, lon, nxt.lat, nxt.lon)
            if dist_to_nxt <= self.MANEUVER_ADVANCE_M:
                self.step_index += 1
                self._last_dist_to_target = None
            else:
                # Also advance if the user clearly jumped ahead to a later step
                best_idx = self.step_index
                best_d = dist_to_nxt
                for idx in range(self.step_index + 1, len(steps)):
                    d = haversine_meters(lat, lon, steps[idx].lat, steps[idx].lon)
                    if d <= self.MANEUVER_ADVANCE_M and d <= best_d:
                        best_d = d
                        best_idx = idx
                if best_idx > self.step_index:
                    self.step_index = best_idx

        cur_step = steps[self.step_index]
        next_step = steps[self.step_index + 1] if self.step_index + 1 < len(steps) else None

        if next_step is not None:
            dist_to_maneuver = haversine_meters(lat, lon, next_step.lat, next_step.lon)
        else:
            dist_to_maneuver = dist_to_dest

        # Estimate remaining distance & ETA along steps
        if arrived:
            rem_dist = 0.0
            rem_dur = 0.0
        elif self.route.is_offline_direct:
            rem_dist = dist_to_dest
            spd = MODE_SPEED_MPS.get(self.route.mode, 10.0)
            rem_dur = rem_dist / spd if spd > 0 else 0.0
        else:
            rem_dist = dist_to_maneuver
            rem_dur = 0.0
            if cur_step.distance_m > 0:
                frac = min(1.0, max(0.0, dist_to_maneuver / cur_step.distance_m))
                rem_dur += cur_step.duration_s * frac
            for s in steps[self.step_index + 1 :]:
                rem_dist += s.distance_m
                rem_dur += s.duration_s
            rem_dist = max(rem_dist, dist_to_dest)

        # Check distance from closest route vertex/segment
        min_poly_dist = self._min_distance_to_route(lat, lon)
        off_route = (not self.route.is_offline_direct) and (min_poly_dist > self.OFF_ROUTE_THRESHOLD_M)

        return NavigationProgress(
            step_index=self.step_index,
            current_step=cur_step,
            next_step=next_step,
            distance_to_maneuver_m=dist_to_maneuver,
            remaining_distance_m=rem_dist,
            remaining_duration_s=rem_dur,
            off_route=off_route,
            arrived=arrived,
        )

    def _min_distance_to_route(self, lat: float, lon: float) -> float:
        coords = self.route.coordinates
        if not coords:
            return 0.0
        if len(coords) == 1:
            return haversine_meters(lat, lon, coords[0][0], coords[0][1])

        best = float("inf")
        # Equirectangular local projection per segment for accurate point-to-segment distance
        cos_lat = max(0.1, abs(math.cos(math.radians(lat))))
        meters_per_deg_lat = 111132.0
        meters_per_deg_lon = 111320.0 * cos_lat

        for (lat1, lon1), (lat2, lon2) in zip(coords, coords[1:]):
            ax = (lon1 - lon) * meters_per_deg_lon
            ay = (lat1 - lat) * meters_per_deg_lat
            bx = (lon2 - lon) * meters_per_deg_lon
            by = (lat2 - lat) * meters_per_deg_lat
            dx = bx - ax
            dy = by - ay
            denom = dx * dx + dy * dy
            if denom <= 1e-6:
                d = (ax * ax + ay * ay) ** 0.5
            else:
                t = max(0.0, min(1.0, -(ax * dx + ay * dy) / denom))
                px = ax + t * dx
                py = ay + t * dy
                d = (px * px + py * py) ** 0.5
            if d < best:
                best = d
        return best

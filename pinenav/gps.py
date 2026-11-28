"""ModemManager hardware GNSS + GeoClue2 location provider for PineNav."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import gi

gi.require_version("Geoclue", "2.0")
from gi.repository import Geoclue, Gio, GLib

from . import APP_ID
from .tiles import bearing_degrees, haversine_meters

MAX_ACCEPTED_ACCURACY_M = 500.0
GEOIP_KEYWORDS = ("ipf", "fallback", "geoip")
KNOTS_TO_MPS = 0.5144444


def is_coarse_fallback(accuracy: Optional[float], description: str = "") -> bool:
    """Return True if a location fix is a coarse GeoIP/WiFi fallback rather than real GNSS."""
    desc_low = (description or "").lower()
    if any(kw in desc_low for kw in GEOIP_KEYWORDS):
        return True
    if accuracy is None or not math.isfinite(accuracy) or accuracy > MAX_ACCEPTED_ACCURACY_M:
        return True
    return False


def _nmea_coord_to_decimal(coord_str: str, hemi: str) -> Optional[float]:
    """Convert NMEA DDMM.MMMM / DDDMM.MMMM + N/S/E/W into signed decimal degrees."""
    s = (coord_str or "").strip()
    h = (hemi or "").strip().upper()
    if not s or h not in ("N", "S", "E", "W") or "." not in s:
        return None
    dot = s.index(".")
    if dot < 3:
        return None
    try:
        deg = int(s[: dot - 2])
        mins = float(s[dot - 2 :])
    except ValueError:
        return None
    val = deg + (mins / 60.0)
    if h in ("S", "W"):
        val = -val
    if h in ("N", "S") and abs(val) > 90.0:
        return None
    if h in ("E", "W") and abs(val) > 180.0:
        return None
    return val


def parse_nmea_block(nmea_text: str) -> dict:
    """Parse an NMEA 0183 sentence batch into coordinates, motion, and satellite counts."""
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt: Optional[float] = None
    hdop: Optional[float] = None
    speed_mps: Optional[float] = None
    heading: Optional[float] = None
    satellites_used: int = 0

    gsv_in_view: set[str] = set()
    gsv_tracking: set[str] = set()

    for raw_line in (nmea_text or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("$"):
            continue
        if "*" in line:
            line = line.split("*", 1)[0]
        parts = line.split(",")
        talker_msg = parts[0][1:].upper()
        msg_type = talker_msg[-3:] if len(talker_msg) >= 3 else talker_msg

        try:
            if msg_type == "GGA" and len(parts) >= 10:
                fix_q = int(parts[6] or "0")
                if parts[7]:
                    satellites_used = max(satellites_used, int(parts[7]))
                if fix_q >= 1:
                    parsed_lat = _nmea_coord_to_decimal(parts[2], parts[3])
                    parsed_lon = _nmea_coord_to_decimal(parts[4], parts[5])
                    if parsed_lat is not None and parsed_lon is not None:
                        lat, lon = parsed_lat, parsed_lon
                    if parts[8]:
                        hdop = float(parts[8])
                    if parts[9]:
                        alt = float(parts[9])

            elif msg_type == "GNS" and len(parts) >= 10:
                # $GNGNS,time,lat,NS,lon,EW,posMode,numSV,HDOP,alt,...
                mode = (parts[6] or "").upper()
                if parts[7]:
                    satellites_used = max(satellites_used, int(parts[7]))
                if any(c in ("A", "D", "R", "F") for c in mode):
                    parsed_lat = _nmea_coord_to_decimal(parts[2], parts[3])
                    parsed_lon = _nmea_coord_to_decimal(parts[4], parts[5])
                    if parsed_lat is not None and parsed_lon is not None:
                        lat, lon = parsed_lat, parsed_lon
                    if parts[8]:
                        hdop = float(parts[8])
                    if parts[9]:
                        alt = float(parts[9])

            elif msg_type == "RMC" and len(parts) >= 9:
                if (parts[2] or "").upper() == "A":
                    parsed_lat = _nmea_coord_to_decimal(parts[3], parts[4])
                    parsed_lon = _nmea_coord_to_decimal(parts[5], parts[6])
                    if parsed_lat is not None and parsed_lon is not None:
                        lat, lon = parsed_lat, parsed_lon
                    if parts[7]:
                        speed_mps = float(parts[7]) * KNOTS_TO_MPS
                    if parts[8]:
                        hdg = float(parts[8])
                        if 0.0 <= hdg <= 360.0 and (speed_mps or 0.0) >= 0.4:
                            heading = hdg

            elif msg_type == "VTG" and len(parts) >= 8:
                if parts[7]:
                    spd_kmh = float(parts[7])
                    if spd_kmh >= 0.0:
                        speed_mps = spd_kmh / 3.6
                if parts[1]:
                    hdg = float(parts[1])
                    if 0.0 <= hdg <= 360.0 and (speed_mps or 0.0) >= 0.4:
                        heading = hdg

            elif msg_type == "GSA" and len(parts) >= 17:
                used_sats = [p for p in parts[3:15] if p]
                if used_sats:
                    satellites_used = max(satellites_used, len(used_sats))
                if parts[16]:
                    v = float(parts[16])
                    if hdop is None and 0.1 <= v <= 99.0:
                        hdop = v

            elif msg_type == "GSV" and len(parts) >= 4:
                talker = talker_msg[:2]
                for idx in range(4, len(parts) - 3, 4):
                    prn = parts[idx].strip()
                    snr_s = parts[idx + 3].strip() if idx + 3 < len(parts) else ""
                    if not prn:
                        continue
                    key = f"{talker}:{prn}"
                    gsv_in_view.add(key)
                    if snr_s:
                        try:
                            if float(snr_s) > 0:
                                gsv_tracking.add(key)
                        except ValueError:
                            pass
        except (ValueError, IndexError):
            continue

    accuracy: Optional[float] = None
    if hdop is not None and math.isfinite(hdop) and hdop > 0.0:
        accuracy = max(3.0, hdop * 5.0)
    elif lat is not None and lon is not None:
        accuracy = 15.0

    return {
        "latitude": lat,
        "longitude": lon,
        "altitude": alt,
        "accuracy": accuracy,
        "heading": heading,
        "speed_mps": speed_mps,
        "satellites_used": satellites_used,
        "satellites_tracking": len(gsv_tracking),
        "satellites_in_view": len(gsv_in_view),
    }


@dataclass
class GPSFix:
    """Snapshot of a device GPS/location fix."""

    latitude: float
    longitude: float
    altitude: Optional[float] = None
    accuracy: Optional[float] = None
    heading: Optional[float] = None
    speed_mps: Optional[float] = None
    timestamp_utc: float = field(default_factory=time.time)
    description: str = ""
    source: str = "gnss"
    satellites_used: int = 0
    satellites_in_view: int = 0

    def format_coords(self) -> str:
        """Return compact human-readable coordinates."""
        lat_ref = "N" if self.latitude >= 0 else "S"
        lon_ref = "E" if self.longitude >= 0 else "W"
        base = f"{abs(self.latitude):.5f}° {lat_ref}, {abs(self.longitude):.5f}° {lon_ref}"
        if self.accuracy is not None and self.accuracy > 0:
            return f"{base} (±{round(self.accuracy)}m)"
        return base


class LocationProvider:
    """Hardware-first GNSS provider polling ModemManager NMEA + driving GeoClue2."""

    def __init__(
        self,
        on_status_change: Optional[Callable[[str, Optional[GPSFix]], None]] = None,
        on_sat_update: Optional[Callable[[int, int, int], None]] = None,
    ) -> None:
        self.on_status_change = on_status_change
        self.on_sat_update = on_sat_update
        self.status: str = "off"  # "off" | "searching" | "fix" | "error"
        self.last_error: Optional[str] = None
        self._latest_fix: Optional[GPSFix] = None
        self._last_gnss_time: float = 0.0
        self._sat_counts: tuple[int, int, int] = (0, 0, 0)

        self._cancellable: Optional[Gio.Cancellable] = None
        self._bus: Optional[Gio.DBusConnection] = None
        self._client: Optional[Geoclue.ClientProxy] = None
        self._loc_sig_id: Optional[int] = None
        self._mm_timer_id: Optional[int] = None
        self._mm_modem_path: Optional[str] = None
        self._active_token: int = 0

    def _emit_status(self, status: str, fix: Optional[GPSFix] = None) -> None:
        self.status = status
        if self.on_status_change:
            self.on_status_change(status, fix)

    def _emit_sats(self, tracking: int, in_view: int, used: int) -> None:
        self._sat_counts = (tracking, in_view, used)
        if self.on_sat_update:
            self.on_sat_update(tracking, in_view, used)

    def get_satellites(self) -> tuple[int, int, int]:
        """Return (tracking, in_view, used) satellite counts."""
        return self._sat_counts

    def start(self) -> None:
        """Start hardware ModemManager GNSS polling and GeoClue2 client asynchronously."""
        self.stop()
        self._active_token += 1
        token = self._active_token
        self.last_error = None
        self._cancellable = Gio.Cancellable()
        self._emit_status("searching", self._latest_fix)

        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, self._cancellable)
            # Start ModemManager hardware GNSS discovery & polling
            self._discover_modem(token)
            self._mm_timer_id = GLib.timeout_add(1500, self._poll_modem_gnss, token)

            # Also keep GeoClue2 active so ModemManager gps-nmea remains enabled
            Geoclue.ManagerProxy.new(
                self._bus,
                Gio.DBusProxyFlags.NONE,
                "org.freedesktop.GeoClue2",
                "/org/freedesktop/GeoClue2/Manager",
                self._cancellable,
                self._on_manager_ready,
                token,
            )
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
                self._emit_status("error", None)

    # ---- ModemManager Hardware GNSS Polling ----

    def _discover_modem(self, token: int) -> None:
        if not self._bus or token != self._active_token:
            return
        self._bus.call(
            "org.freedesktop.ModemManager1",
            "/org/freedesktop/ModemManager1",
            "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects",
            None,
            GLib.VariantType("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NONE,
            3000,
            self._cancellable,
            self._on_mm_objects,
            token,
        )

    def _on_mm_objects(self, bus: Gio.DBusConnection, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            out = bus.call_finish(res)
            objs = out.unpack()[0]
            for obj_path, ifaces in objs.items():
                if "org.freedesktop.ModemManager1.Modem.Location" in ifaces:
                    self._mm_modem_path = str(obj_path)
                    self._poll_modem_gnss(token)
                    return
        except Exception:
            pass

    def _poll_modem_gnss(self, token: int) -> bool:
        if token != self._active_token or not self._bus:
            return False
        if not self._mm_modem_path:
            self._discover_modem(token)
            return True
        self._bus.call(
            "org.freedesktop.ModemManager1",
            self._mm_modem_path,
            "org.freedesktop.ModemManager1.Modem.Location",
            "GetLocation",
            None,
            GLib.VariantType("(a{uv})"),
            Gio.DBusCallFlags.NONE,
            2500,
            self._cancellable,
            self._on_mm_location,
            token,
        )
        return True

    def _on_mm_location(self, bus: Gio.DBusConnection, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            out = bus.call_finish(res)
            loc_dict = out.unpack()[0]
        except Exception:
            return

        # Key 4 = MM_MODEM_LOCATION_SOURCE_GPS_NMEA (string)
        # Key 2 = MM_MODEM_LOCATION_SOURCE_GPS_RAW (dict)
        nmea_text = loc_dict.get(4)
        raw_dict = loc_dict.get(2)
        parsed = parse_nmea_block(nmea_text) if isinstance(nmea_text, str) else {}

        tracking = int(parsed.get("satellites_tracking") or 0)
        in_view = int(parsed.get("satellites_in_view") or 0)
        used = int(parsed.get("satellites_used") or 0)
        self._emit_sats(tracking, in_view, used)

        lat = parsed.get("latitude")
        lon = parsed.get("longitude")
        alt = parsed.get("altitude")
        acc = parsed.get("accuracy")
        hdg = parsed.get("heading")
        spd = parsed.get("speed_mps")

        if (lat is None or lon is None) and isinstance(raw_dict, dict):
            try:
                rlat = float(raw_dict.get("latitude"))
                rlon = float(raw_dict.get("longitude"))
                if math.isfinite(rlat) and math.isfinite(rlon) and not (rlat == 0.0 and rlon == 0.0):
                    lat, lon = rlat, rlon
                    if alt is None and "altitude" in raw_dict:
                        alt = float(raw_dict["altitude"])
                    if acc is None:
                        acc = 15.0
            except Exception:
                pass

        if lat is None or lon is None:
            return

        now = time.time()
        self._last_gnss_time = now
        prev = self._latest_fix
        if prev is not None:
            dt = now - prev.timestamp_utc
            if 0.2 <= dt <= 15.0:
                moved = haversine_meters(prev.latitude, prev.longitude, lat, lon)
                if moved >= 3.0:
                    if hdg is None:
                        hdg = bearing_degrees(prev.latitude, prev.longitude, lat, lon)
                    if spd is None:
                        spd = moved / dt

        fix = GPSFix(
            latitude=lat,
            longitude=lon,
            altitude=alt,
            accuracy=acc,
            heading=hdg,
            speed_mps=spd,
            timestamp_utc=now,
            description=f"EG25-G GNSS ({used or tracking} sats)",
            source="gnss",
            satellites_used=used or tracking,
            satellites_in_view=in_view,
        )
        self._latest_fix = fix
        self._emit_status("fix", fix)

    # ---- GeoClue2 Backup Client (filtered against GeoIP fallbacks) ----

    def _on_manager_ready(self, _src, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            mgr = Geoclue.ManagerProxy.new_finish(res)
            mgr.call_get_client(self._cancellable, self._on_client_path_ready, token)
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
                if self._latest_fix is None:
                    self._emit_status("error", None)

    def _on_client_path_ready(self, mgr: Geoclue.ManagerProxy, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token or not self._bus:
            return
        try:
            client_path = mgr.call_get_client_finish(res)
            Geoclue.ClientProxy.new(
                self._bus,
                Gio.DBusProxyFlags.NONE,
                "org.freedesktop.GeoClue2",
                client_path,
                self._cancellable,
                self._on_client_ready,
                token,
            )
        except Exception:
            pass

    def _on_client_ready(self, _src, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            client = Geoclue.ClientProxy.new_finish(res)
            self._client = client
            client.set_property("desktop-id", APP_ID)
            client.set_property("requested-accuracy-level", Geoclue.AccuracyLevel.EXACT)
            client.set_property("distance-threshold", 0)
            client.set_property("time-threshold", 1)
            self._loc_sig_id = client.connect("location-updated", self._on_location_updated, token)
            client.call_start(self._cancellable, self._on_client_started, token)
        except Exception:
            pass

    def _on_client_started(self, client: Geoclue.ClientProxy, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            client.call_start_finish(res)
            loc_path = getattr(client.props, "location", "/")
            if isinstance(loc_path, str) and loc_path and loc_path != "/":
                self._fetch_location(loc_path, token)
        except Exception:
            pass

    def _on_location_updated(self, _client: Geoclue.ClientProxy, _old_path: str, new_path: str, token: int) -> None:
        if token != self._active_token or not new_path or new_path == "/":
            return
        self._fetch_location(new_path, token)

    def _fetch_location(self, loc_path: str, token: int) -> None:
        if not self._bus:
            return
        Geoclue.LocationProxy.new(
            self._bus,
            Gio.DBusProxyFlags.NONE,
            "org.freedesktop.GeoClue2",
            loc_path,
            self._cancellable,
            self._on_location_proxy_ready,
            token,
        )

    def _on_location_proxy_ready(self, _src, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        # Prefer direct hardware GNSS whenever it updated recently
        if (time.time() - self._last_gnss_time) < 10.0:
            return
        try:
            loc = Geoclue.LocationProxy.new_finish(res)
            fix = self._extract_fix(loc, prev_fix=self._latest_fix)
            if fix is not None:
                self._latest_fix = fix
                self._emit_status("fix", fix)
        except Exception:
            pass

    @staticmethod
    def _extract_fix(loc: Geoclue.Location, prev_fix: Optional[GPSFix] = None) -> Optional[GPSFix]:
        try:
            lat = float(loc.props.latitude)
            lon = float(loc.props.longitude)
        except Exception:
            return None
        if not (math.isfinite(lat) and math.isfinite(lon)):
            return None
        if abs(lat) > 90.0 or abs(lon) > 180.0:
            return None

        acc: Optional[float] = None
        try:
            raw_acc = float(loc.props.accuracy)
            if math.isfinite(raw_acc) and 0.0 <= raw_acc <= 1e7:
                acc = raw_acc
        except Exception:
            pass

        desc = ""
        try:
            desc = str(loc.props.description or "")
        except Exception:
            pass

        # Reject coarse WiFi/GeoIP fallback guesses (e.g. "ipf fallback", accuracy > 500m)
        if is_coarse_fallback(acc, desc):
            return None

        alt: Optional[float] = None
        try:
            raw_alt = float(loc.props.altitude)
            if math.isfinite(raw_alt) and -10000.0 <= raw_alt <= 100000.0:
                alt = raw_alt
        except Exception:
            pass

        hdg: Optional[float] = None
        try:
            raw_hdg = float(loc.props.heading)
            if math.isfinite(raw_hdg) and 0.0 <= raw_hdg <= 360.0:
                hdg = raw_hdg
        except Exception:
            pass

        speed: Optional[float] = None
        try:
            raw_spd = float(loc.props.speed)
            if math.isfinite(raw_spd) and 0.0 <= raw_spd <= 500.0:
                speed = raw_spd
        except Exception:
            pass

        ts = time.time()
        try:
            raw_ts = loc.props.timestamp
            if isinstance(raw_ts, (tuple, list)) and len(raw_ts) >= 1 and float(raw_ts[0]) > 0:
                ts = float(raw_ts[0])
        except Exception:
            pass

        if prev_fix is not None:
            dt = ts - prev_fix.timestamp_utc
            if 0.2 <= dt <= 15.0:
                moved = haversine_meters(prev_fix.latitude, prev_fix.longitude, lat, lon)
                if moved >= 3.0:
                    if hdg is None:
                        hdg = bearing_degrees(prev_fix.latitude, prev_fix.longitude, lat, lon)
                    if speed is None:
                        speed = moved / dt

        return GPSFix(
            latitude=lat,
            longitude=lon,
            altitude=alt,
            accuracy=acc,
            heading=hdg,
            speed_mps=speed,
            timestamp_utc=ts,
            description=desc,
            source="geoclue",
        )

    def inject_fix(self, fix: GPSFix) -> None:
        """Inject a GPS fix (useful for simulation/testing) through the live status callback."""
        self._latest_fix = fix
        self._emit_status("fix", fix)

    def get_fix(self, max_age_seconds: float = 300.0) -> Optional[GPSFix]:
        """Return latest GPS fix if active and within max_age_seconds."""
        if self.status == "off" or not self._latest_fix:
            return None
        if time.time() - self._latest_fix.timestamp_utc > max_age_seconds:
            return None
        return self._latest_fix

    def stop(self) -> None:
        """Stop ModemManager GNSS polling and GeoClue client cleanly."""
        self._active_token += 1
        if self._mm_timer_id is not None:
            try:
                GLib.source_remove(self._mm_timer_id)
            except Exception:
                pass
            self._mm_timer_id = None
        self._mm_modem_path = None
        if self._cancellable:
            try:
                self._cancellable.cancel()
            except Exception:
                pass
            self._cancellable = None
        if self._client:
            if self._loc_sig_id is not None:
                try:
                    self._client.disconnect(self._loc_sig_id)
                except Exception:
                    pass
                self._loc_sig_id = None
            try:
                self._client.call_stop(None, None)
            except Exception:
                pass
            self._client = None
        self._bus = None
        if self.status != "off":
            self._emit_status("off", None)

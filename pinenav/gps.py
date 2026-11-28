"""GeoClue2 / ModemManager GPS location provider for PineNav."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import gi

gi.require_version("Geoclue", "2.0")
from gi.repository import Geoclue, Gio

from . import APP_ID
from .tiles import bearing_degrees, haversine_meters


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

    def format_coords(self) -> str:
        """Return compact human-readable coordinates."""
        lat_ref = "N" if self.latitude >= 0 else "S"
        lon_ref = "E" if self.longitude >= 0 else "W"
        base = f"{abs(self.latitude):.5f}° {lat_ref}, {abs(self.longitude):.5f}° {lon_ref}"
        if self.accuracy is not None and self.accuracy > 0:
            return f"{base} (±{round(self.accuracy)}m)"
        return base


class LocationProvider:
    """Non-blocking asynchronous GeoClue2 client that activates ModemManager GPS cleanly."""

    def __init__(
        self,
        on_status_change: Optional[Callable[[str, Optional[GPSFix]], None]] = None,
    ) -> None:
        self.on_status_change = on_status_change
        self.status: str = "off"  # "off" | "searching" | "fix" | "error"
        self.last_error: Optional[str] = None
        self._latest_fix: Optional[GPSFix] = None

        self._cancellable: Optional[Gio.Cancellable] = None
        self._bus: Optional[Gio.DBusConnection] = None
        self._client: Optional[Geoclue.ClientProxy] = None
        self._loc_sig_id: Optional[int] = None
        self._active_token: int = 0

    def _emit_status(self, status: str, fix: Optional[GPSFix] = None) -> None:
        self.status = status
        if self.on_status_change:
            self.on_status_change(status, fix)

    def start(self) -> None:
        """Begin acquiring GPS/location updates asynchronously."""
        self.stop()
        self._active_token += 1
        token = self._active_token
        self.last_error = None
        self._cancellable = Gio.Cancellable()
        self._emit_status("searching", self._latest_fix)

        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, self._cancellable)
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

    def _on_manager_ready(self, _src, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            mgr = Geoclue.ManagerProxy.new_finish(res)
            mgr.call_get_client(self._cancellable, self._on_client_path_ready, token)
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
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
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
                self._emit_status("error", None)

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
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
                self._emit_status("error", None)

    def _on_client_started(self, client: Geoclue.ClientProxy, res: Gio.AsyncResult, token: int) -> None:
        if token != self._active_token:
            return
        try:
            client.call_start_finish(res)
            loc_path = getattr(client.props, "location", "/")
            if isinstance(loc_path, str) and loc_path and loc_path != "/":
                self._fetch_location(loc_path, token)
        except Exception as e:
            if token == self._active_token:
                self.last_error = str(e)
                self._emit_status("error", None)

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

        alt: Optional[float] = None
        try:
            raw_alt = float(loc.props.altitude)
            if math.isfinite(raw_alt) and -10000.0 <= raw_alt <= 100000.0:
                alt = raw_alt
        except Exception:
            pass

        acc: Optional[float] = None
        try:
            raw_acc = float(loc.props.accuracy)
            if math.isfinite(raw_acc) and 0.0 <= raw_acc <= 1e7:
                acc = raw_acc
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

        desc = ""
        try:
            desc = str(loc.props.description or "")
        except Exception:
            pass

        ts = time.time()
        try:
            raw_ts = loc.props.timestamp
            if isinstance(raw_ts, (tuple, list)) and len(raw_ts) >= 1 and float(raw_ts[0]) > 0:
                ts = float(raw_ts[0])
        except Exception:
            pass

        # Estimate heading/speed from consecutive fixes if modem NMEA didn't provide them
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
        """Stop GeoClue client so ModemManager can power down GPS."""
        self._active_token += 1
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

"""Slippy-map math, SQLite offline tile store, Shumate DataSource, and region downloader."""

from __future__ import annotations

import concurrent.futures
import io
import math
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import gi
import requests
from PIL import Image, ImageDraw

gi.require_version("Shumate", "1.0")
from gi.repository import Gio, GLib, Shumate

from . import DATA_DIR, OSM_TILE_URL, TILE_DB_PATH, USER_AGENT

MAX_LATITUDE = 85.05112878
MAX_REGION_TILES = 4000
ESTIMATED_KB_PER_TILE = 20.0


def clamp_lat(lat: float) -> float:
    """Clamp latitude to Web Mercator bounds."""
    return max(-MAX_LATITUDE, min(MAX_LATITUDE, lat))


def wrap_lon(lon: float) -> float:
    """Normalize longitude into [-180, 180]."""
    if lon == 180.0 or lon == -180.0:
        return lon
    return ((lon + 180.0) % 360.0) - 180.0


def latlon_to_tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """Convert geographic (lat, lon) to Web Mercator slippy-map tile (x, y)."""
    lat = clamp_lat(lat)
    lon = max(-180.0, min(180.0, lon))
    n = 1 << zoom
    lat_rad = math.radians(lat)
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    x = max(0, min(n - 1, x))
    y = max(0, min(n - 1, y))
    return x, y


def tile_to_latlon(x: int, y: int, zoom: int) -> tuple[float, float]:
    """Return NW corner (lat, lon) of slippy-map tile (x, y) at zoom."""
    n = 1 << zoom
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    lat = math.degrees(lat_rad)
    return lat, lon


def enumerate_bbox_tiles(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    min_zoom: int,
    max_zoom: int,
) -> list[tuple[int, int, int]]:
    """Enumerate all (z, x, y) tiles intersecting the given bounding box."""
    lat_lo = clamp_lat(min(min_lat, max_lat))
    lat_hi = clamp_lat(max(min_lat, max_lat))
    lon_lo = max(-180.0, min(min_lon, max_lon))
    lon_hi = min(180.0, max(min_lon, max_lon))

    tiles: list[tuple[int, int, int]] = []
    for z in range(max(0, min_zoom), min(19, max_zoom) + 1):
        x0, y0 = latlon_to_tile(lat_hi, lon_lo, z)
        x1, y1 = latlon_to_tile(lat_lo, lon_hi, z)
        x_start, x_end = min(x0, x1), max(x0, x1)
        y_start, y_end = min(y0, y1), max(y0, y1)
        for x in range(x_start, x_end + 1):
            for y in range(y_start, y_end + 1):
                tiles.append((z, x, y))
    return tiles


def estimate_download(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    min_zoom: int,
    max_zoom: int,
) -> tuple[int, float]:
    """Return (tile_count, estimated_megabytes) for a bounding box and zoom span."""
    lat_lo = clamp_lat(min(min_lat, max_lat))
    lat_hi = clamp_lat(max(min_lat, max_lat))
    lon_lo = max(-180.0, min(min_lon, max_lon))
    lon_hi = min(180.0, max(min_lon, max_lon))

    count = 0
    for z in range(max(0, min_zoom), min(19, max_zoom) + 1):
        x0, y0 = latlon_to_tile(lat_hi, lon_lo, z)
        x1, y1 = latlon_to_tile(lat_lo, lon_hi, z)
        count += (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1)
    est_mb = (count * ESTIMATED_KB_PER_TILE) / 1024.0
    return count, est_mb


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two coordinates in meters."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def bearing_degrees(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial compass bearing in degrees [0, 360) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _build_placeholder_tile() -> bytes:
    """Create a subtle 256x256 PNG tile shown when offline and uncached."""
    img = Image.new("RGBA", (256, 256), (235, 238, 242, 255))
    draw = ImageDraw.Draw(img)
    for pos in range(0, 256, 64):
        draw.line([(pos, 0), (pos, 255)], fill=(220, 224, 230, 255), width=1)
        draw.line([(0, pos), (255, pos)], fill=(220, 224, 230, 255), width=1)
    draw.rectangle([(0, 0), (255, 255)], outline=(212, 217, 224, 255), width=1)
    draw.text((98, 120), "Offline", fill=(150, 158, 170, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


OFFLINE_PLACEHOLDER_PNG: bytes = _build_placeholder_tile()


class TileStore:
    """Thread-safe SQLite store for cached OSM tiles, offline regions, places, routes, and settings."""

    def __init__(self, db_path: Path = TILE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=15000")
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        with self._write_lock:
            conn = self._conn()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tiles (
                    z INTEGER NOT NULL,
                    x INTEGER NOT NULL,
                    y INTEGER NOT NULL,
                    data BLOB NOT NULL,
                    size INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (z, x, y)
                );
                CREATE TABLE IF NOT EXISTS regions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    min_lat REAL NOT NULL,
                    max_lat REAL NOT NULL,
                    min_lon REAL NOT NULL,
                    max_lon REAL NOT NULL,
                    min_zoom INTEGER NOT NULL,
                    max_zoom INTEGER NOT NULL,
                    tile_count INTEGER NOT NULL,
                    bytes_size INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS saved_places (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    address TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS saved_routes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    start_lat REAL NOT NULL,
                    start_lon REAL NOT NULL,
                    end_lat REAL NOT NULL,
                    end_lon REAL NOT NULL,
                    distance_m REAL NOT NULL,
                    duration_s REAL NOT NULL,
                    route_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    # ---- Tile operations ----

    def get_tile(self, z: int, x: int, y: int) -> Optional[bytes]:
        row = self._conn().execute(
            "SELECT data FROM tiles WHERE z = ? AND x = ? AND y = ?",
            (z, x, y),
        ).fetchone()
        return bytes(row["data"]) if row is not None else None

    def has_tile(self, z: int, x: int, y: int) -> bool:
        row = self._conn().execute(
            "SELECT 1 FROM tiles WHERE z = ? AND x = ? AND y = ?",
            (z, x, y),
        ).fetchone()
        return row is not None

    def count_cached_in_tiles(self, coords: list[tuple[int, int, int]]) -> int:
        """Count how many (z, x, y) tiles from coords are already cached."""
        if not coords:
            return 0
        conn = self._conn()
        cached = 0
        # Query per zoom level using x/y ranges to stay fast even for thousands of tiles
        by_zoom: dict[int, list[tuple[int, int]]] = {}
        for z, x, y in coords:
            by_zoom.setdefault(z, []).append((x, y))
        for z, xys in by_zoom.items():
            xs = [p[0] for p in xys]
            ys = [p[1] for p in xys]
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM tiles
                WHERE z = ? AND x BETWEEN ? AND ? AND y BETWEEN ? AND ?
                """,
                (z, min(xs), max(xs), min(ys), max(ys)),
            ).fetchone()
            if row:
                cached += int(row["cnt"])
        return min(cached, len(coords))

    def put_tile(self, z: int, x: int, y: int, data: bytes) -> None:
        now = time.time()
        size = len(data)
        with self._write_lock:
            conn = self._conn()
            conn.execute(
                """
                INSERT INTO tiles (z, x, y, data, size, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(z, x, y) DO UPDATE SET
                    data = excluded.data,
                    size = excluded.size,
                    updated_at = excluded.updated_at
                """,
                (z, x, y, sqlite3.Binary(data), size, now),
            )
            conn.commit()

    def get_cache_stats(self) -> dict:
        conn = self._conn()
        t_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(size), 0) AS total_bytes FROM tiles"
        ).fetchone()
        r_row = conn.execute("SELECT COUNT(*) AS cnt FROM regions").fetchone()
        return {
            "tile_count": int(t_row["cnt"]) if t_row else 0,
            "total_bytes": int(t_row["total_bytes"]) if t_row else 0,
            "region_count": int(r_row["cnt"]) if r_row else 0,
        }

    # ---- Region management ----

    def list_regions(self) -> list[dict]:
        rows = self._conn().execute(
            """
            SELECT id, name, min_lat, max_lat, min_lon, max_lon,
                   min_zoom, max_zoom, tile_count, bytes_size, created_at
            FROM regions
            ORDER BY created_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def save_region(
        self,
        name: str,
        min_lat: float,
        max_lat: float,
        min_lon: float,
        max_lon: float,
        min_zoom: int,
        max_zoom: int,
        tile_count: int,
        bytes_size: int,
    ) -> int:
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute(
                """
                INSERT INTO regions (
                    name, min_lat, max_lat, min_lon, max_lon,
                    min_zoom, max_zoom, tile_count, bytes_size, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    min(min_lat, max_lat),
                    max(min_lat, max_lat),
                    min(min_lon, max_lon),
                    max(min_lon, max_lon),
                    min_zoom,
                    max_zoom,
                    tile_count,
                    bytes_size,
                    time.time(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def _tile_set_for_regions(self, regions: list[dict]) -> set[tuple[int, int, int]]:
        protected: set[tuple[int, int, int]] = set()
        for reg in regions:
            protected.update(
                enumerate_bbox_tiles(
                    reg["min_lat"],
                    reg["max_lat"],
                    reg["min_lon"],
                    reg["max_lon"],
                    int(reg["min_zoom"]),
                    int(reg["max_zoom"]),
                )
            )
        return protected

    def delete_region(self, region_id: int) -> int:
        """Delete a saved region and any of its tiles not covered by remaining regions."""
        all_regions = self.list_regions()
        target = next((r for r in all_regions if r["id"] == region_id), None)
        remaining = [r for r in all_regions if r["id"] != region_id]

        deleted_tiles = 0
        with self._write_lock:
            conn = self._conn()
            conn.execute("DELETE FROM regions WHERE id = ?", (region_id,))
            if target is not None:
                target_tiles = set(
                    enumerate_bbox_tiles(
                        target["min_lat"],
                        target["max_lat"],
                        target["min_lon"],
                        target["max_lon"],
                        int(target["min_zoom"]),
                        int(target["max_zoom"]),
                    )
                )
                protected = self._tile_set_for_regions(remaining)
                to_delete = list(target_tiles - protected)
                for chunk_start in range(0, len(to_delete), 500):
                    chunk = to_delete[chunk_start : chunk_start + 500]
                    conn.executemany(
                        "DELETE FROM tiles WHERE z = ? AND x = ? AND y = ?",
                        chunk,
                    )
                deleted_tiles = len(to_delete)
            conn.execute("PRAGMA optimize")
            conn.commit()
        return deleted_tiles

    def clear_unpinned_cache(self) -> int:
        """Delete cached tiles that do not belong to any saved offline region."""
        regions = self.list_regions()
        protected = self._tile_set_for_regions(regions)
        with self._write_lock:
            conn = self._conn()
            if not protected:
                cur = conn.execute("DELETE FROM tiles")
                deleted = cur.rowcount
            else:
                rows = conn.execute("SELECT z, x, y FROM tiles").fetchall()
                to_delete = [
                    (r["z"], r["x"], r["y"])
                    for r in rows
                    if (r["z"], r["x"], r["y"]) not in protected
                ]
                for chunk_start in range(0, len(to_delete), 500):
                    conn.executemany(
                        "DELETE FROM tiles WHERE z = ? AND x = ? AND y = ?",
                        to_delete[chunk_start : chunk_start + 500],
                    )
                deleted = len(to_delete)
            conn.execute("PRAGMA optimize")
            conn.commit()
        return max(0, deleted)

    def clear_all_tiles(self) -> None:
        """Remove all regions and all tiles."""
        with self._write_lock:
            conn = self._conn()
            conn.execute("DELETE FROM regions")
            conn.execute("DELETE FROM tiles")
            conn.commit()

    def measure_tiles_bytes(self, coords: list[tuple[int, int, int]]) -> tuple[int, int]:
        """Return (present_count, total_bytes) for the given tile coordinate list."""
        if not coords:
            return 0, 0
        conn = self._conn()
        present = 0
        total_bytes = 0
        coord_set = set(coords)
        by_zoom: dict[int, list[tuple[int, int]]] = {}
        for z, x, y in coords:
            by_zoom.setdefault(z, []).append((x, y))
        for z, xys in by_zoom.items():
            xs = [p[0] for p in xys]
            ys = [p[1] for p in xys]
            rows = conn.execute(
                """
                SELECT x, y, size FROM tiles
                WHERE z = ? AND x BETWEEN ? AND ? AND y BETWEEN ? AND ?
                """,
                (z, min(xs), max(xs), min(ys), max(ys)),
            ).fetchall()
            for r in rows:
                if (z, r["x"], r["y"]) in coord_set:
                    present += 1
                    total_bytes += int(r["size"])
        return present, total_bytes

    # ---- Saved places ----

    def save_place(self, name: str, lat: float, lon: float, address: str = "") -> int:
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute(
                """
                INSERT INTO saved_places (name, lat, lon, address, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, lat, lon, address, time.time()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_saved_places(self) -> list[dict]:
        rows = self._conn().execute(
            "SELECT id, name, lat, lon, address, created_at FROM saved_places ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_saved_place(self, place_id: int) -> None:
        with self._write_lock:
            conn = self._conn()
            conn.execute("DELETE FROM saved_places WHERE id = ?", (place_id,))
            conn.commit()

    # ---- Saved routes ----

    def save_route(
        self,
        name: str,
        mode: str,
        start_lat: float,
        start_lon: float,
        end_lat: float,
        end_lon: float,
        distance_m: float,
        duration_s: float,
        route_json: str,
    ) -> int:
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute(
                """
                INSERT INTO saved_routes (
                    name, mode, start_lat, start_lon, end_lat, end_lon,
                    distance_m, duration_s, route_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    mode,
                    start_lat,
                    start_lon,
                    end_lat,
                    end_lon,
                    distance_m,
                    duration_s,
                    route_json,
                    time.time(),
                ),
            )
            # Keep only the 30 most recent cached routes
            conn.execute(
                """
                DELETE FROM saved_routes
                WHERE id NOT IN (
                    SELECT id FROM saved_routes ORDER BY created_at DESC LIMIT 30
                )
                """
            )
            conn.commit()
            return int(cur.lastrowid)

    def find_cached_route(
        self,
        start_lat: float,
        start_lon: float,
        end_lat: float,
        end_lon: float,
        mode: str,
        tolerance_m: float = 300.0,
    ) -> Optional[dict]:
        rows = self._conn().execute(
            """
            SELECT * FROM saved_routes
            WHERE mode = ?
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (mode,),
        ).fetchall()
        for r in rows:
            d_start = haversine_meters(start_lat, start_lon, r["start_lat"], r["start_lon"])
            d_end = haversine_meters(end_lat, end_lon, r["end_lat"], r["end_lon"])
            if d_start <= tolerance_m and d_end <= tolerance_m:
                return dict(r)
        return None

    # ---- Settings ----

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self._conn().execute(
            "SELECT value FROM settings WHERE key = ?",
            (key,),
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        with self._write_lock:
            conn = self._conn()
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )
            conn.commit()


class OfflineFirstTileSource(Shumate.DataSource):
    """Shumate DataSource serving cached SQLite tiles first and enforcing strict Offline Mode."""

    def __init__(self, tile_store: TileStore, offline_mode: bool = False) -> None:
        super().__init__()
        self.tile_store = tile_store
        self.offline_mode = offline_mode
        self._stop_event = threading.Event()
        self._queue: queue.Queue = queue.Queue()
        self._thread_local = threading.local()
        self._sessions_lock = threading.Lock()
        self._sessions: list[requests.Session] = []
        self._workers: list[threading.Thread] = []
        for idx in range(4):
            t = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name=f"pinenav-tile-{idx}",
            )
            t.start()
            self._workers.append(t)
        self.set_min_zoom_level(0)
        self.set_max_zoom_level(19)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                return
            req, x, y, zoom_level, cancellable = item
            try:
                self._fetch_and_deliver(req, x, y, zoom_level, cancellable)
            except Exception:
                pass

    def _http_session(self) -> requests.Session:
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": USER_AGENT})
            self._thread_local.session = sess
            with self._sessions_lock:
                self._sessions.append(sess)
        return sess

    @staticmethod
    def _emit_cancelled(req: Shumate.DataSourceRequest) -> None:
        if req.is_completed():
            return
        try:
            err = GLib.Error.new_literal(
                Gio.io_error_quark(),
                "Cancelled",
                int(Gio.IOErrorEnum.CANCELLED),
            )
            req.emit_error(err)
        except Exception:
            pass

    def _emit_on_main(
        self,
        req: Shumate.DataSourceRequest,
        png_bytes: bytes,
        cancellable: Optional[Gio.Cancellable],
    ) -> None:
        def _deliver() -> bool:
            if req.is_completed():
                return False
            if cancellable is not None and cancellable.is_cancelled():
                self._emit_cancelled(req)
                return False
            try:
                req.emit_data(GLib.Bytes.new(png_bytes), True)
            except Exception:
                self._emit_cancelled(req)
            return False

        GLib.idle_add(_deliver)

    def do_start_request(
        self,
        x: int,
        y: int,
        zoom_level: int,
        cancellable: Optional[Gio.Cancellable],
    ) -> Shumate.DataSourceRequest:
        req = Shumate.DataSourceRequest.new(x, y, zoom_level)

        if cancellable is not None and cancellable.is_cancelled():
            GLib.idle_add(lambda: (self._emit_cancelled(req), False)[1])
            return req

        cached = self.tile_store.get_tile(zoom_level, x, y)
        if cached is not None:
            self._emit_on_main(req, cached, cancellable)
            return req

        if self.offline_mode or self._stop_event.is_set():
            self._emit_on_main(req, OFFLINE_PLACEHOLDER_PNG, cancellable)
            return req

        self._queue.put((req, x, y, zoom_level, cancellable))
        return req

    def _fetch_and_deliver(
        self,
        req: Shumate.DataSourceRequest,
        x: int,
        y: int,
        z: int,
        cancellable: Optional[Gio.Cancellable],
    ) -> None:
        if cancellable is not None and cancellable.is_cancelled():
            GLib.idle_add(lambda: (self._emit_cancelled(req), False)[1])
            return

        # Re-check cache inside worker in case a concurrent download just stored it
        cached = self.tile_store.get_tile(z, x, y)
        if cached is not None:
            self._emit_on_main(req, cached, cancellable)
            return

        if self.offline_mode:
            self._emit_on_main(req, OFFLINE_PLACEHOLDER_PNG, cancellable)
            return

        url = OSM_TILE_URL.format(z=z, x=x, y=y)
        data: Optional[bytes] = None
        try:
            resp = self._http_session().get(url, timeout=10.0)
            if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                data = resp.content
                self.tile_store.put_tile(z, x, y, data)
        except Exception:
            data = None

        self._emit_on_main(
            req,
            data if data is not None else OFFLINE_PLACEHOLDER_PNG,
            cancellable,
        )

    def shutdown(self) -> None:
        """Stop background tile workers and close open HTTP sessions without blocking exit."""
        self._stop_event.set()
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                req = item[0]
                self._emit_cancelled(req)
        for _ in self._workers:
            self._queue.put(None)
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass


def create_renderer(source: OfflineFirstTileSource) -> Shumate.RasterRenderer:
    """Create a fresh Shumate.RasterRenderer backed by the given tile source."""
    return Shumate.RasterRenderer.new_full(
        "pinenav-osm",
        "OpenStreetMap",
        "© OpenStreetMap contributors",
        "https://www.openstreetmap.org/copyright",
        0,
        19,
        256,
        Shumate.MapProjection.MERCATOR,
        source,
    )


class RegionDownloader:
    """Cancellable background downloader for offline OpenStreetMap tile regions."""

    def __init__(self, tile_store: TileStore) -> None:
        self.tile_store = tile_store
        self._cancel_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def cancel(self) -> None:
        """Signal any active region download to stop."""
        self._cancel_event.set()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(
        self,
        name: str,
        min_lat: float,
        max_lat: float,
        min_lon: float,
        max_lon: float,
        min_zoom: int,
        max_zoom: int,
        on_progress: Optional[Callable[[int, int, int, int, int], None]] = None,
        on_complete: Optional[Callable[[bool, bool, Optional[int], dict], None]] = None,
    ) -> None:
        """Start downloading tiles for the given bounding box on a background thread."""
        self._cancel_event.clear()
        coords = enumerate_bbox_tiles(min_lat, max_lat, min_lon, max_lon, min_zoom, max_zoom)
        self._thread = threading.Thread(
            target=self._run,
            args=(
                name,
                min_lat,
                max_lat,
                min_lon,
                max_lon,
                min_zoom,
                max_zoom,
                coords,
                on_progress,
                on_complete,
            ),
            daemon=True,
            name="pinenav-region-dl",
        )
        self._thread.start()

    def _run(
        self,
        name: str,
        min_lat: float,
        max_lat: float,
        min_lon: float,
        max_lon: float,
        min_zoom: int,
        max_zoom: int,
        coords: list[tuple[int, int, int]],
        on_progress: Optional[Callable[[int, int, int, int, int], None]],
        on_complete: Optional[Callable[[bool, bool, Optional[int], dict], None]],
    ) -> None:
        total = len(coords)
        done = 0
        downloaded = 0
        skipped = 0
        failed = 0
        fetched_bytes = 0
        lock = threading.Lock()
        thread_local = threading.local()

        def get_sess() -> requests.Session:
            s = getattr(thread_local, "sess", None)
            if s is None:
                s = requests.Session()
                s.headers.update({"User-Agent": USER_AGENT})
                thread_local.sess = s
            return s

        def fetch_one(tile: tuple[int, int, int]) -> None:
            nonlocal done, downloaded, skipped, failed, fetched_bytes
            if self._cancel_event.is_set():
                return
            z, x, y = tile
            existing = self.tile_store.get_tile(z, x, y)
            if existing is not None:
                with lock:
                    done += 1
                    skipped += 1
                    fetched_bytes += len(existing)
                    snap = (done, total, fetched_bytes, skipped, failed)
                if on_progress:
                    on_progress(*snap)
                return

            ok_bytes = 0
            was_ok = False
            try:
                resp = get_sess().get(OSM_TILE_URL.format(z=z, x=x, y=y), timeout=12.0)
                if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                    self.tile_store.put_tile(z, x, y, resp.content)
                    ok_bytes = len(resp.content)
                    was_ok = True
            except Exception:
                was_ok = False

            # Polite OSM tile policy pacing
            time.sleep(0.05)

            with lock:
                done += 1
                if was_ok:
                    downloaded += 1
                    fetched_bytes += ok_bytes
                else:
                    failed += 1
                snap = (done, total, fetched_bytes, skipped, failed)
            if on_progress:
                on_progress(*snap)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="pinenav-dl",
        ) as pool:
            futures = [pool.submit(fetch_one, tile) for tile in coords]
            for fut in futures:
                if self._cancel_event.is_set():
                    break
                try:
                    fut.result()
                except Exception:
                    pass

        cancelled = self._cancel_event.is_set()
        region_id: Optional[int] = None
        present_count, total_bytes = self.tile_store.measure_tiles_bytes(coords)
        success = (not cancelled) and present_count > 0

        if success:
            region_id = self.tile_store.save_region(
                name=name.strip() or "Offline Region",
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=min_lon,
                max_lon=max_lon,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                tile_count=present_count,
                bytes_size=total_bytes,
            )

        stats = {
            "total": total,
            "done": done,
            "downloaded": downloaded,
            "skipped": skipped,
            "failed": failed,
            "present_count": present_count,
            "bytes_size": total_bytes,
        }
        if on_complete:
            on_complete(success, cancelled, region_id, stats)

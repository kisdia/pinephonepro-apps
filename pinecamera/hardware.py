"""Hardware discovery and control for PinePhone Pro cameras, flash, lens, and orientation."""

from __future__ import annotations

import atexit
import fcntl
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

# Ensure PipeWire / Wayland runtime dir is set even when launched from unusual contexts
if not os.environ.get("XDG_RUNTIME_DIR"):
    runtime_dir = f"/run/user/{os.getuid()}"
    if os.path.isdir(runtime_dir):
        os.environ["XDG_RUNTIME_DIR"] = runtime_dir

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

Gst.init(None)

FLASH_BRIGHTNESS_PATH = "/sys/class/leds/white:flash/brightness"
SHUTTER_SOUND_PATH = "/usr/share/sounds/freedesktop/stereo/camera-shutter.oga"

REAR_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536", "2104x1560", "4208x3120"]
FRONT_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536"]
# OnePlus 6 (SDM845) hardware sensor modes (SoftISP trims 8 border px from raw Bayer width)
IMX376_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536", "2584x1940"]
IMX371_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536", "3200x2400", "3840x2160", "4648x3496"]
IMX519_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2320x1744", "3840x2160", "4648x3496"]


def resolution_label(res: str) -> str:
    """Human-readable label for a capture resolution string."""
    labels = {
        "4648x3496": "4648×3496 (16MP Full)",
        "4208x3120": "4208×3120 (13MP Full)",
        "3840x2160": "3840×2160 (4K UHD)",
        "3200x2400": "3200×2400 (7.7MP)",
        "2584x1940": "2584×1940 (5MP Native)",
        "2320x1744": "2320×1744 (4MP Native)",
        "2104x1560": "2104×1560 (Native)",
    }
    return labels.get(res, res.replace("x", "×"))

VALID_ORIENTATIONS = {"normal", "left-up", "right-up", "bottom-up"}

# Autofocus sweep presets for rear dw9714 VCM lens (0=infinity resting, 1023=closest macro)
FOCUS_MODE_CHOICES: list[tuple[str, str]] = [
    ("auto", "Auto"),
    ("macro", "Macro (Close-Up)"),
    ("documents", "Documents"),
]

FOCUS_MODE_PRESETS: dict[str, dict[str, float | int | str]] = {
    "auto": {
        "label": "Auto",
        "init_pos": 160,
        "min_pos": 0,
        "max_pos": 896,
        "coarse_step": 128,
        "fine_half": 96,
        "fine_step": 32,
        "micro_half": 24,
        "micro_step": 12,
        "roi_frac": 0.25,
    },
    "macro": {
        "label": "Macro (Close-Up)",
        "init_pos": 780,
        "min_pos": 540,
        "max_pos": 1020,
        "coarse_step": 80,
        "fine_half": 64,
        "fine_step": 24,
        "micro_half": 18,
        "micro_step": 9,
        "roi_frac": 0.20,
    },
    "documents": {
        "label": "Documents",
        "init_pos": 520,
        "min_pos": 300,
        "max_pos": 780,
        "coarse_step": 80,
        "fine_half": 64,
        "fine_step": 24,
        "micro_half": 18,
        "micro_step": 9,
        "roi_frac": 0.45,
    },
}

REAR_SHUTTER_CHOICES: list[tuple[str, int]] = [
    ("1/1000s", 1000),
    ("1/500s", 2000),
    ("1/250s", 4000),
    ("1/125s", 8000),
    ("1/60s", 16667),
    ("1/30s", 33333),
    ("1/15s", 66667),
    ("1/8s", 125000),
]
RAW_FLIP_METHODS = {
    "none",
    "clockwise",
    "rotate-180",
    "counterclockwise",
    "horizontal-flip",
    "vertical-flip",
    "upper-left-diagonal",
    "upper-right-diagonal",
}


@dataclass
class CameraInfo:
    """Metadata and verified capabilities for a PipeWire/libcamera video source."""

    node_name: str
    camera_path: str
    label: str
    facing: str  # "rear" or "front"
    sensor: str
    sensor_rotation: int = 90
    supported_resolutions: list[str] = field(default_factory=list)
    default_resolution: str = "1280x720"
    has_flash: bool = False
    has_focus: bool = False
    node_id: Optional[int] = None

    def flip_method(
        self,
        rotation_override: str = "auto",
        mirror_front: bool = True,
        device_orientation: str = "normal",
    ) -> str:
        """Return GStreamer videoflip method string for upright viewfinder display."""
        if rotation_override in RAW_FLIP_METHODS:
            return rotation_override

        orient_map = {
            "auto": device_orientation if device_orientation in VALID_ORIENTATIONS else "normal",
            "portrait": "normal",
            "landscape-left": "left-up",
            "landscape-right": "right-up",
            "portrait-flipped": "bottom-up",
        }
        eff = orient_map.get(rotation_override, "normal")
        mirrored = (self.facing == "front") and mirror_front

        # OnePlus 6 front sensor (imx371) reports sensor_rotation=90 (PipeWire rotate-270 / CCW);
        # horizontal-flip + CCW gives upright mirrored preview, rotate-180 + CCW gives upright un-mirrored.
        if self.facing == "front" and "imx371" in (self.sensor or "").lower() and self.sensor_rotation == 90:
            if eff == "normal":
                return "horizontal-flip" if mirrored else "rotate-180"
            if eff == "left-up":
                return "upper-left-diagonal" if mirrored else "counterclockwise"
            if eff == "right-up":
                return "upper-right-diagonal" if mirrored else "clockwise"
            if eff == "bottom-up":
                return "vertical-flip" if mirrored else "none"

        # PinePhone Pro front sensor (ov8858) is mounted at sensor_rotation=90
        if self.sensor_rotation == 90:
            if eff == "normal":
                return "vertical-flip" if mirrored else "rotate-180"
            if eff == "left-up":
                return "upper-right-diagonal" if mirrored else "clockwise"
            if eff == "right-up":
                return "upper-left-diagonal" if mirrored else "counterclockwise"
            if eff == "bottom-up":
                return "horizontal-flip" if mirrored else "none"

        # Rear sensor (imx258) reports sensor_rotation=270 on PinePhone Pro
        if self.sensor_rotation == 270:
            if eff == "normal":
                return "horizontal-flip" if mirrored else "none"
            if eff == "left-up":
                return "upper-right-diagonal" if mirrored else "clockwise"
            if eff == "right-up":
                return "upper-left-diagonal" if mirrored else "counterclockwise"
            if eff == "bottom-up":
                return "vertical-flip" if mirrored else "rotate-180"

        # Generic fallback for other sensors
        if eff == "left-up":
            return "horizontal-flip" if mirrored else "none"
        if eff == "right-up":
            return "vertical-flip" if mirrored else "rotate-180"
        return "horizontal-flip" if mirrored else "none"


# Mutter/Phoc logical monitor transform -> iio-sensor-proxy orientation convention
DISPLAY_TRANSFORM_TO_ORIENTATION: dict[int, str] = {
    0: "normal",
    1: "left-up",
    2: "bottom-up",
    3: "right-up",
}


class OrientationMonitor:
    """Monitors live Phosh/Phoc DisplayConfig transform with iio-sensor-proxy fallback."""

    def __init__(self, on_change: Optional[Callable[[str], None]] = None) -> None:
        self.on_change = on_change
        self.orientation: str = "normal"
        self._session_bus: Optional[Gio.DBusConnection] = None
        self._dc_sub_id: Optional[int] = None
        self._proxy: Optional[Gio.DBusProxy] = None
        self._sig_id: Optional[int] = None

        try:
            self._session_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._dc_sub_id = self._session_bus.signal_subscribe(
                "org.gnome.Mutter.DisplayConfig",
                "org.gnome.Mutter.DisplayConfig",
                "MonitorsChanged",
                "/org/gnome/Mutter/DisplayConfig",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_display_monitors_changed,
            )
        except Exception:
            self._session_bus = None
            self._dc_sub_id = None

        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            self._proxy = Gio.DBusProxy.new_sync(
                bus,
                Gio.DBusProxyFlags.NONE,
                None,
                "net.hadess.SensorProxy",
                "/net/hadess/SensorProxy",
                "net.hadess.SensorProxy",
                None,
            )
            self._sig_id = self._proxy.connect("g-properties-changed", self._on_props_changed)
        except Exception:
            self._proxy = None

        self.refresh()

    def _query_display_config(self) -> Optional[str]:
        """Read current Phosh/Phoc logical monitor transform via org.gnome.Mutter.DisplayConfig."""
        if not self._session_bus:
            return None
        try:
            res = self._session_bus.call_sync(
                "org.gnome.Mutter.DisplayConfig",
                "/org/gnome/Mutter/DisplayConfig",
                "org.gnome.Mutter.DisplayConfig",
                "GetCurrentState",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                800,
                None,
            )
            unpacked = res.unpack() if res else None
            logical_monitors = unpacked[2] if unpacked and len(unpacked) >= 3 else ()
            chosen = None
            for lm in logical_monitors:
                if len(lm) >= 5 and lm[4]:  # primary monitor
                    chosen = lm
                    break
            if chosen is None and logical_monitors:
                chosen = logical_monitors[0]
            if chosen is not None and len(chosen) >= 4:
                transform = int(chosen[3]) % 4
                return DISPLAY_TRANSFORM_TO_ORIENTATION.get(transform)
        except Exception:
            pass
        return None

    def _query_sensor_proxy(self) -> Optional[str]:
        """Passive read-only query of iio-sensor-proxy cached AccelerometerOrientation."""
        if not self._proxy:
            return None
        try:
            # Do NOT call ClaimAccelerometer (denied for unprivileged users); read cached properties
            res = self._proxy.call_sync(
                "org.freedesktop.DBus.Properties.GetAll",
                GLib.Variant("(s)", ("net.hadess.SensorProxy",)),
                Gio.DBusCallFlags.NONE,
                800,
                None,
            )
            props = res.unpack()[0] if res else {}
            orient = props.get("AccelerometerOrientation")
            if isinstance(orient, str) and orient in VALID_ORIENTATIONS:
                return orient
        except Exception:
            pass
        return None

    def refresh(self) -> str:
        """Query live Phosh DisplayConfig transform (or SensorProxy fallback) and update orientation."""
        orient = self._query_display_config()
        if orient is None:
            orient = self._query_sensor_proxy()
        if orient in VALID_ORIENTATIONS:
            self.orientation = orient
        return self.orientation

    def _on_display_monitors_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        _signal: str,
        _params: GLib.Variant,
    ) -> None:
        old = self.orientation
        new = self.refresh()
        if new != old and self.on_change:
            self.on_change(new)

    def _on_props_changed(self, _proxy: Gio.DBusProxy, changed: GLib.Variant, _invalidated) -> None:
        try:
            data = changed.unpack()
            new_orient = data.get("AccelerometerOrientation")
            if isinstance(new_orient, str) and new_orient in VALID_ORIENTATIONS:
                if new_orient != self.orientation:
                    self.orientation = new_orient
                    if self.on_change:
                        self.on_change(new_orient)
        except Exception:
            pass

    def close(self) -> None:
        if self._session_bus and self._dc_sub_id is not None:
            try:
                self._session_bus.signal_unsubscribe(self._dc_sub_id)
            except Exception:
                pass
            self._dc_sub_id = None
        self._session_bus = None
        if self._proxy and self._sig_id is not None:
            try:
                self._proxy.disconnect(self._sig_id)
            except Exception:
                pass
            self._sig_id = None
        self._proxy = None


def _build_camera_info(
    node_name: str,
    cam_path: str,
    sensor: str,
    location: str,
    rotation: int,
    node_id: Optional[int] = None,
) -> CameraInfo:
    sensor_low = sensor.lower()
    if location == "front" or "ov8858" in sensor_low or "imx371" in sensor_low or (
        "36" in cam_path and location != "back"
    ):
        facing = "front"
        label = "Front Camera"
        if "imx371" in sensor_low:
            resolutions = list(IMX371_RESOLUTIONS)
            default_res = "1600x1200"
        else:
            resolutions = list(FRONT_RESOLUTIONS)
            default_res = "1280x720"
        has_flash = False
        has_focus = False
    else:
        facing = "rear"
        label = "Rear Camera"
        default_res = "1280x720"
        if "imx519" in sensor_low:
            resolutions = list(IMX519_RESOLUTIONS)
        elif "imx376" in sensor_low:
            resolutions = list(IMX376_RESOLUTIONS)
        else:
            resolutions = list(REAR_RESOLUTIONS)
        has_flash = os.path.exists(FLASH_BRIGHTNESS_PATH)
        has_focus = FocusController.find_lens_subdev_for_sensor(sensor_low) is not None

    return CameraInfo(
        node_name=node_name,
        camera_path=cam_path,
        label=label,
        facing=facing,
        sensor=sensor,
        sensor_rotation=rotation,
        supported_resolutions=resolutions,
        default_resolution=default_res,
        has_flash=has_flash,
        has_focus=has_focus,
        node_id=node_id,
    )


def _discover_via_pw_dump() -> list[CameraInfo]:
    """Query PipeWire directly via pw-dump without initializing libcamera in-process."""
    if not shutil.which("pw-dump"):
        return []
    try:
        out = subprocess.check_output(["pw-dump"], text=True, timeout=3.0)
        objs = json.loads(out)
    except Exception:
        return []

    cameras: list[CameraInfo] = []
    for obj in objs:
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("media.class") != "Video/Source":
            continue
        node_name = str(props.get("node.name") or "")
        dev_api = str(props.get("device.api") or "")
        if dev_api != "libcamera" and "libcamera" not in node_name:
            continue
        location = str(props.get("api.libcamera.location") or "").lower()
        cam_path = str(props.get("api.libcamera.path") or "")
        sensor = str(
            props.get("device.product.name")
            or props.get("node.nick")
            or props.get("node.description")
            or "camera"
        )
        try:
            rotation = int(props.get("api.libcamera.rotation") or 90)
        except (TypeError, ValueError):
            rotation = 90
        raw_id = obj.get("id")
        node_id = int(raw_id) if isinstance(raw_id, int) else None
        cameras.append(_build_camera_info(node_name, cam_path, sensor, location, rotation, node_id))
    return cameras


def discover_cameras() -> list[CameraInfo]:
    """Discover libcamera cameras via PipeWire pw-dump (falling back to Gst.DeviceMonitor)."""
    cameras = _discover_via_pw_dump()
    if not cameras:
        mon = Gst.DeviceMonitor.new()
        mon.add_filter("Video/Source", None)
        if mon.start():
            try:
                for dev in mon.get_devices():
                    props = dev.get_properties()
                    if not props:
                        continue
                    node_name = props.get_string("node.name") or ""
                    dev_api = props.get_string("device.api") or ""
                    if dev_api != "libcamera" and "libcamera" not in node_name:
                        continue
                    location = (props.get_string("api.libcamera.location") or "").lower()
                    cam_path = props.get_string("api.libcamera.path") or ""
                    sensor = (
                        props.get_string("device.product.name")
                        or props.get_string("device.description")
                        or "camera"
                    )
                    rot_str = props.get_string("api.libcamera.rotation") or "90"
                    try:
                        rotation = int(rot_str)
                    except ValueError:
                        rotation = 90
                    cameras.append(_build_camera_info(node_name, cam_path, sensor, location, rotation))
            finally:
                mon.stop()

    # Always order rear cameras first; on OnePlus 6 keep imx376 before imx519 for stable startup
    def _cam_sort_key(c: CameraInfo) -> tuple[int, int, str]:
        s = c.sensor.lower()
        rear_rank = 0 if c.facing == "rear" else 1
        sensor_rank = 0 if "imx376" in s else (1 if "imx258" in s else (2 if "imx519" in s else 3))
        return (rear_rank, sensor_rank, c.node_name)

    cameras.sort(key=_cam_sort_key)

    # Disambiguate labels when a phone exposes multiple rear or front cameras (e.g. OnePlus 6)
    rear_cams = [c for c in cameras if c.facing == "rear"]
    if len(rear_cams) > 1:
        for c in rear_cams:
            if c.sensor and c.sensor.lower() != "camera":
                c.label = f"Rear Camera ({c.sensor})"
    front_cams = [c for c in cameras if c.facing == "front"]
    if len(front_cams) > 1:
        for c in front_cams:
            if c.sensor and c.sensor.lower() != "camera":
                c.label = f"Front Camera ({c.sensor})"
    return cameras


def _resolve_camera_node_id(cam: CameraInfo) -> Optional[int]:
    """Resolve current PipeWire numeric node ID for a discovered camera."""
    if cam.node_id is not None:
        return cam.node_id
    for discovered in _discover_via_pw_dump():
        if discovered.node_name == cam.node_name and discovered.node_id is not None:
            cam.node_id = discovered.node_id
            return cam.node_id
    return None


def _set_pipewire_props(node_id: int, param_body: str) -> bool:
    """Invoke pw-cli set-param Props on a PipeWire video source node safely."""
    if not shutil.which("pw-cli"):
        return False
    try:
        res = subprocess.run(
            ["pw-cli", "set-param", str(node_id), "Props", param_body],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


class FrontExposureHelper:
    """PipeWire manual-exposure + software AE loop for ov8858 whose IPA defaults to min exposure."""

    DEFAULT_EXPOSURE_US = 28000
    DEFAULT_GAIN = 7.0
    AE_ENABLE_PROP_ID = 16777217

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.exposure_us: int = self.DEFAULT_EXPOSURE_US
        self.gain: float = self.DEFAULT_GAIN
        self.ev_bias: float = 0.0
        self._node_id: Optional[int] = None
        self._node_name: str = ""
        self._ae_prop_id: int = self.AE_ENABLE_PROP_ID
        self._last_applied_t: float = 0.0

    def _resolve_node_id(self, cam: CameraInfo) -> Optional[int]:
        if cam.node_id is not None and self._node_name == cam.node_name:
            return cam.node_id
        nid = _resolve_camera_node_id(cam)
        if nid is not None:
            self._node_name = cam.node_name
            self._node_id = nid
            return nid
        return None

    def reset(self) -> None:
        with self._lock:
            self.exposure_us = self.DEFAULT_EXPOSURE_US
            self.gain = self.DEFAULT_GAIN
            self._last_applied_t = 0.0

    def apply(self, cam: CameraInfo) -> bool:
        """Disable libcamera's broken AE on ov8858 and push exposure/gain via PipeWire Props."""
        if cam.facing != "front" or not shutil.which("pw-cli"):
            return False
        # Only needed for PinePhone Pro ov8858 whose RKISP1 IPA defaults to minimum exposure.
        s = (cam.sensor or "").lower()
        if s and "ov8858" not in s and s not in ("front", "camera"):
            return False
        with self._lock:
            nid = self._resolve_node_id(cam)
            if nid is None:
                return False
            param = (
                f"{{ {self._ae_prop_id}: false, "
                f"exposure: {int(self.exposure_us)}, "
                f"gain: {self.gain:.2f} }}"
            )
            if _set_pipewire_props(nid, param):
                self._last_applied_t = time.monotonic()
                return True
            return False

    def step_from_luma(self, cam: CameraInfo, mean_luma: float, ev_bias: Optional[float] = None) -> bool:
        """Adjust ov8858 exposure/gain smoothly toward EV-adjusted target luma (0..255)."""
        if cam.facing != "front":
            return False
        s = (cam.sensor or "").lower()
        if s and "ov8858" not in s and s not in ("front", "camera"):
            return False
        with self._lock:
            if ev_bias is not None:
                self.ev_bias = max(-2.0, min(2.0, float(ev_bias)))
            target = max(45.0, min(170.0, 95.0 * (2.0 ** (self.ev_bias * 0.45))))
            low_thresh = target * 0.74
            high_thresh = target * 1.37
            old_exp = self.exposure_us
            old_gain = self.gain
            if mean_luma < low_thresh:
                ratio = min(2.2, target / max(mean_luma, 4.0))
                if self.exposure_us < 33000:
                    self.exposure_us = min(33000, int(round(self.exposure_us * ratio)))
                else:
                    self.gain = min(15.5, round(self.gain * (1.0 + 0.55 * (ratio - 1.0)), 2))
            elif mean_luma > high_thresh:
                ratio = max(0.45, target / max(mean_luma, 1.0))
                if self.gain > 1.2:
                    self.gain = max(1.0, round(self.gain * ratio, 2))
                else:
                    self.exposure_us = max(500, int(round(self.exposure_us * ratio)))
            changed = (abs(self.exposure_us - old_exp) >= 250) or (abs(self.gain - old_gain) >= 0.2)
            stale = (time.monotonic() - self._last_applied_t) > 4.0
        if changed or stale:
            return self.apply(cam)
        return False


class RearCameraController:
    """PipeWire hardware exposure and white balance control for rear imx258 camera."""

    AE_ENABLE_PROP_ID = 16777217
    AWB_ENABLE_PROP_ID = 16777231
    COLOUR_GAINS_PROP_ID = 16777234

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.exposure_mode: str = "auto"  # "auto" | "manual"
        self.exposure_us: int = 16667
        self.gain: float = 2.0
        self.wb_mode: str = "auto"

    def set_exposure(
        self,
        *,
        mode: Optional[str] = None,
        exposure_us: Optional[int] = None,
        gain: Optional[float] = None,
    ) -> None:
        """Update cached exposure settings to push onto the rear PipeWire node."""
        with self._lock:
            if mode in ("auto", "manual"):
                self.exposure_mode = mode
            if exposure_us is not None:
                self.exposure_us = max(100, min(680000, int(exposure_us)))
            if gain is not None:
                self.gain = max(1.0, min(16.0, float(gain)))

    def set_white_balance(self, wb_mode: str) -> None:
        """Update cached white balance mode."""
        with self._lock:
            self.wb_mode = wb_mode or "auto"

    def apply(self, cam: CameraInfo) -> bool:
        """Push current exposure and white balance Props onto the active rear camera node."""
        if cam.facing != "rear" or not shutil.which("pw-cli"):
            return False
        # Only PinePhone Pro RKISP1 imx258 exposes these PipeWire AE/AWB Props IDs.
        s = (cam.sensor or "").lower()
        if s and "imx258" not in s and s not in ("rear", "camera"):
            return False
        nid = _resolve_camera_node_id(cam)
        if nid is None:
            return False

        with self._lock:
            exp_mode = self.exposure_mode
            exp_us = self.exposure_us
            gain = self.gain
            wb_mode = self.wb_mode

        if exp_mode == "manual":
            exp_param = f"{{ {self.AE_ENABLE_PROP_ID}: false, exposure: {int(exp_us)}, gain: {gain:.2f} }}"
        else:
            exp_param = f"{{ {self.AE_ENABLE_PROP_ID}: true }}"

        ok_exp = _set_pipewire_props(nid, exp_param)

        # Keep RKISP1 AWB enabled so manual presets don't lose neutral base gains (applied in software WB + CCM).
        _set_pipewire_props(nid, f"{{ {self.AWB_ENABLE_PROP_ID}: true }}")

        return ok_exp


class BatteryPowerMonitor:
    """Sysfs battery state monitor with short TTL caching for power-aware capture."""

    LOW_VOLTAGE_MV = 3650
    LOW_CAPACITY_PCT = 25

    def __init__(self, power_supply_dir: str = "/sys/class/power_supply", cache_ttl: float = 5.0) -> None:
        self.power_supply_dir = power_supply_dir
        self.cache_ttl = float(cache_ttl)
        self._lock = threading.Lock()
        self._cached_at: float = 0.0
        self._cached_state: tuple[str, int, int] = ("Unknown", 100, 0)

    def _find_battery_dir(self) -> Optional[str]:
        preferred = os.path.join(self.power_supply_dir, "rk818-battery")
        if os.path.isdir(preferred):
            return preferred
        try:
            for name in sorted(os.listdir(self.power_supply_dir)):
                p = os.path.join(self.power_supply_dir, name)
                if not os.path.isdir(p):
                    continue
                type_path = os.path.join(p, "type")
                try:
                    with open(type_path, "r", encoding="utf-8") as fh:
                        if fh.read().strip().lower() == "battery":
                            return p
                except OSError:
                    continue
        except OSError:
            pass
        return None

    @staticmethod
    def _read_str(path: str, default: str = "") -> str:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return default

    def read_state(self, force: bool = False) -> tuple[str, int, int]:
        """Return (status, capacity_pct, voltage_mv) from battery sysfs."""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._cached_at) < self.cache_ttl and self._cached_at > 0.0:
                return self._cached_state
            bdir = self._find_battery_dir()
            if not bdir:
                state = ("Unknown", 100, 0)
            else:
                status = self._read_str(os.path.join(bdir, "status"), "Unknown")
                try:
                    cap = int(self._read_str(os.path.join(bdir, "capacity"), "100"))
                except ValueError:
                    cap = 100
                try:
                    v_raw = int(self._read_str(os.path.join(bdir, "voltage_now"), "0"))
                    v_mv = v_raw // 1000 if v_raw > 10000 else v_raw
                except ValueError:
                    v_mv = 0
                state = (status, cap, v_mv)
            self._cached_state = state
            self._cached_at = now
            return state

    def is_on_battery(self) -> bool:
        status, _cap, _mv = self.read_state()
        return status == "Discharging"

    def is_low_power_battery(self) -> bool:
        status, cap, v_mv = self.read_state()
        if status != "Discharging":
            return False
        if v_mv > 0 and v_mv < self.LOW_VOLTAGE_MV:
            return True
        if 0 <= cap <= self.LOW_CAPACITY_PCT:
            return True
        return False

    def recommended_worker_threads(self) -> int:
        return 1 if self.is_on_battery() else 2

    def recommended_preview_fps(self) -> int:
        return 15 if self.is_on_battery() else 20


class FlashController:
    """Safe controller for the camera white:flash LED (supports binary and 0..255 LEDs)."""

    def __init__(self, path: str = FLASH_BRIGHTNESS_PATH) -> None:
        self.path = path
        self.available = os.path.exists(path) and os.access(path, os.W_OK)
        self.max_brightness = self._read_max_brightness(path)
        self._lock = threading.Lock()
        self._is_on = False
        atexit.register(self.cleanup)

    @staticmethod
    def _read_max_brightness(brightness_path: str) -> int:
        max_path = os.path.join(os.path.dirname(brightness_path), "max_brightness")
        try:
            with open(max_path, "r", encoding="utf-8") as fh:
                val = int(fh.read().strip())
                return max(1, val)
        except (OSError, ValueError):
            return 1

    def _write(self, value: int) -> bool:
        if not self.available:
            return False
        clamped = max(0, min(self.max_brightness, int(value)))
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(f"{clamped}\n")
            self._is_on = clamped > 0
            return True
        except OSError:
            return False

    def set_torch(self, enabled: bool) -> bool:
        """Enable or disable continuous torch mode."""
        with self._lock:
            torch_val = max(1, self.max_brightness // 2) if self.max_brightness > 1 else 1
            return self._write(torch_val if enabled else 0)

    def strobe_on(self) -> bool:
        """Turn flash LED on for photo capture."""
        with self._lock:
            return self._write(self.max_brightness)

    def strobe_off(self) -> bool:
        """Turn flash LED off after photo capture."""
        with self._lock:
            return self._write(0)

    def is_on(self) -> bool:
        return self._is_on

    def cleanup(self) -> None:
        """Ensure flash LED is off on exit."""
        with self._lock:
            if self.available:
                self._write(0)


class FocusController:
    """VCM autofocus lens controller (dw9714, lc898217xc, etc.) via V4L2 subdevice."""

    KNOWN_LENS_PREFIXES = ("dw9714", "lc898217", "ak7375", "gt9764")
    _VIDIOC_G_CTRL = 0xC008561B
    _VIDIOC_S_CTRL = 0xC008561C
    _V4L2_CID_FOCUS_ABSOLUTE = 0x009A090A

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.subdev: Optional[str] = self.find_lens_subdev()
        self.min_val = 0
        self.max_val = 1023
        self.default_val = 0
        self.available = False
        if self.subdev and shutil.which("v4l2-ctl"):
            self._probe_range()

    @staticmethod
    def _subdev_has_focus_ctrl(dev_path: str) -> bool:
        """Check whether a V4L2 subdevice exposes V4L2_CID_FOCUS_ABSOLUTE."""
        if not os.path.exists(dev_path) or not shutil.which("v4l2-ctl"):
            return False
        try:
            res = subprocess.run(
                ["v4l2-ctl", "-d", dev_path, "--list-ctrls"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return "focus_absolute" in res.stdout
        except Exception:
            return False

    @classmethod
    def find_lens_subdev_for_sensor(cls, sensor: Optional[str] = None) -> Optional[str]:
        """Locate the VCM/focus V4L2 subdevice matching a specific camera sensor.

        Supports both standalone VCM lens subdevices (dw9714, lc898217xc, etc.)
        and sensor subdevices that expose V4L2_CID_FOCUS_ABSOLUTE directly
        (e.g. OnePlus 6 patched imx519 16-001a with ancillary LC898217XC VCM).
        """
        sensor_low = (sensor or "").strip().lower()
        entries: list[tuple[str, str]] = []
        for name_file in sorted(glob.glob("/sys/class/video4linux/v4l-subdev*/name")):
            try:
                with open(name_file, "r", encoding="utf-8") as fh:
                    name = fh.read().strip().lower()
                dev_name = os.path.basename(os.path.dirname(name_file))
                dev_path = f"/dev/{dev_name}"
                if os.path.exists(dev_path):
                    entries.append((name, dev_path))
            except OSError:
                continue

        # 1. If a specific sensor is requested, prefer its own subdev when it exposes focus_absolute
        if sensor_low:
            for name, dev_path in entries:
                if name.startswith(sensor_low) and cls._subdev_has_focus_ctrl(dev_path):
                    return dev_path
            # On OnePlus 6, lc898217xc 17-0074 belongs exclusively to secondary rear imx376;
            # never bind it to imx519 or front sensors.
            if "imx519" in sensor_low or "imx371" in sensor_low or "ov8858" in sensor_low:
                return None

        # 2. Fall back to a standalone VCM lens subdevice (dw9714, lc898217xc, etc.)
        for name, dev_path in entries:
            if name.startswith(cls.KNOWN_LENS_PREFIXES):
                return dev_path
        return None

    @classmethod
    def find_lens_subdev(cls) -> Optional[str]:
        """Dynamically locate a supported VCM lens V4L2 subdevice path."""
        return cls.find_lens_subdev_for_sensor(None)

    def bind_for_camera(self, camera: Optional[CameraInfo]) -> bool:
        """Re-bind the focus controller to the lens subdev for the active camera."""
        if camera is not None and camera.facing == "front":
            new_subdev = None
        else:
            sensor = camera.sensor if camera is not None else None
            new_subdev = self.find_lens_subdev_for_sensor(sensor)
        with self._lock:
            if new_subdev == self.subdev and (self.available or new_subdev is None):
                return self.available
            self.subdev = new_subdev
            self.min_val = 0
            self.max_val = 1023
            self.default_val = 0
            self.available = False
        if self.subdev and shutil.which("v4l2-ctl"):
            self._probe_range()
        return self.available

    def _probe_range(self) -> None:
        if not self.subdev:
            return
        try:
            res = subprocess.run(
                ["v4l2-ctl", "-d", self.subdev, "--list-ctrls"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            m = re.search(
                r"focus_absolute.*min=(\d+)\s+max=(\d+).*default=(\d+)",
                res.stdout,
            )
            if m:
                self.min_val = int(m.group(1))
                self.max_val = int(m.group(2))
                self.default_val = int(m.group(3))
                self.available = True
        except Exception:
            self.available = False

    def get_focus(self) -> Optional[int]:
        """Read current raw focus_absolute value (fast direct V4L2 ioctl with v4l2-ctl fallback)."""
        if not self.available or not self.subdev:
            return None
        with self._lock:
            try:
                fd = os.open(self.subdev, os.O_RDWR)
                try:
                    buf = bytearray(struct.pack("Ii", self._V4L2_CID_FOCUS_ABSOLUTE, 0))
                    fcntl.ioctl(fd, self._VIDIOC_G_CTRL, buf)
                    return int(struct.unpack("Ii", buf)[1])
                finally:
                    os.close(fd)
            except OSError:
                pass
            try:
                res = subprocess.run(
                    ["v4l2-ctl", "-d", self.subdev, "--get-ctrl=focus_absolute"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                m = re.search(r"focus_absolute:\s*(\d+)", res.stdout)
                if m:
                    return int(m.group(1))
            except Exception:
                pass
        return None

    def set_focus(self, value: int) -> bool:
        """Set raw focus_absolute value clamped to [min_val, max_val] via fast direct V4L2 ioctl."""
        if not self.available or not self.subdev:
            return False
        clamped = max(self.min_val, min(self.max_val, int(value)))
        with self._lock:
            try:
                fd = os.open(self.subdev, os.O_RDWR)
                try:
                    buf = bytearray(struct.pack("Ii", self._V4L2_CID_FOCUS_ABSOLUTE, clamped))
                    fcntl.ioctl(fd, self._VIDIOC_S_CTRL, buf)
                    return True
                finally:
                    os.close(fd)
            except OSError:
                pass
            try:
                res = subprocess.run(
                    ["v4l2-ctl", "-d", self.subdev, f"--set-ctrl=focus_absolute={clamped}"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                return res.returncode == 0
            except Exception:
                return False

    def set_normalized(self, norm: float) -> int:
        """Set focus from normalized [0.0, 1.0] value and return raw int."""
        norm_c = max(0.0, min(1.0, float(norm)))
        raw = round(self.min_val + norm_c * (self.max_val - self.min_val))
        self.set_focus(raw)
        return raw


def play_shutter_sound() -> None:
    """Play freedesktop camera shutter sound without blocking UI."""
    if not os.path.exists(SHUTTER_SOUND_PATH):
        return

    def _play() -> None:
        pw_play = shutil.which("pw-play")
        if pw_play:
            try:
                subprocess.Popen(
                    [pw_play, SHUTTER_SOUND_PATH],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                pass
        try:
            playbin = Gst.ElementFactory.make("playbin", None)
            if playbin:
                playbin.set_property("uri", f"file://{SHUTTER_SOUND_PATH}")
                playbin.set_state(Gst.State.PLAYING)
        except Exception:
            pass

    threading.Thread(target=_play, daemon=True).start()

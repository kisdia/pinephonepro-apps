"""Hardware discovery and control for PinePhone Pro cameras, flash, lens, and orientation."""

from __future__ import annotations

import atexit
import glob
import os
import re
import shutil
import subprocess
import threading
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

REAR_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536"]
FRONT_RESOLUTIONS = ["1280x720", "1600x1200", "1920x1080", "2048x1536", "3200x2400"]

VALID_ORIENTATIONS = {"normal", "left-up", "right-up", "bottom-up"}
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

        # PinePhone Pro sensors (imx258 rear, ov8858 front) are mounted at sensor_rotation=90
        if self.sensor_rotation == 90:
            if eff == "normal":
                return "upper-right-diagonal" if mirrored else "clockwise"
            if eff == "left-up":
                return "horizontal-flip" if mirrored else "none"
            if eff == "right-up":
                return "vertical-flip" if mirrored else "rotate-180"
            if eff == "bottom-up":
                return "upper-left-diagonal" if mirrored else "counterclockwise"

        # Generic fallback for non-90 sensors
        if eff == "left-up":
            return "horizontal-flip" if mirrored else "none"
        if eff == "right-up":
            return "vertical-flip" if mirrored else "rotate-180"
        return "horizontal-flip" if mirrored else "none"


class OrientationMonitor:
    """Passive read-only monitor for iio-sensor-proxy AccelerometerOrientation."""

    def __init__(self, on_change: Optional[Callable[[str], None]] = None) -> None:
        self.on_change = on_change
        self.orientation: str = "normal"
        self._proxy: Optional[Gio.DBusProxy] = None
        self._sig_id: Optional[int] = None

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
            # Do NOT call ClaimAccelerometer (denied for unprivileged users); read cached/passive properties
            res = self._proxy.call_sync(
                "org.freedesktop.DBus.Properties.GetAll",
                GLib.Variant("(s)", ("net.hadess.SensorProxy",)),
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            props = res.unpack()[0] if res else {}
            init_orient = props.get("AccelerometerOrientation")
            if isinstance(init_orient, str) and init_orient in VALID_ORIENTATIONS:
                self.orientation = init_orient
            self._sig_id = self._proxy.connect("g-properties-changed", self._on_props_changed)
        except Exception:
            self._proxy = None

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
        if self._proxy and self._sig_id is not None:
            try:
                self._proxy.disconnect(self._sig_id)
            except Exception:
                pass
            self._sig_id = None
        self._proxy = None


def discover_cameras() -> list[CameraInfo]:
    """Discover libcamera cameras exposed via PipeWire Gst.DeviceMonitor."""
    cameras: list[CameraInfo] = []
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

                if location == "front" or "ov8858" in sensor.lower() or "36" in cam_path:
                    facing = "front"
                    label = "Front Camera"
                    resolutions = list(FRONT_RESOLUTIONS)
                    has_flash = False
                    has_focus = False
                else:
                    facing = "rear"
                    label = "Rear Camera"
                    resolutions = list(REAR_RESOLUTIONS)
                    has_flash = os.path.exists(FLASH_BRIGHTNESS_PATH)
                    has_focus = FocusController.find_lens_subdev() is not None

                cameras.append(
                    CameraInfo(
                        node_name=node_name,
                        camera_path=cam_path,
                        label=label,
                        facing=facing,
                        sensor=sensor,
                        sensor_rotation=rotation,
                        supported_resolutions=resolutions,
                        default_resolution="1280x720",
                        has_flash=has_flash,
                        has_focus=has_focus,
                    )
                )
        finally:
            mon.stop()

    # Always order rear camera first
    cameras.sort(key=lambda c: 0 if c.facing == "rear" else 1)
    return cameras


class FlashController:
    """Safe controller for the PinePhone Pro white:flash LED."""

    def __init__(self, path: str = FLASH_BRIGHTNESS_PATH) -> None:
        self.path = path
        self.available = os.path.exists(path) and os.access(path, os.W_OK)
        self._lock = threading.Lock()
        self._is_on = False
        atexit.register(self.cleanup)

    def _write(self, value: int) -> bool:
        if not self.available:
            return False
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(f"{1 if value else 0}\n")
            self._is_on = bool(value)
            return True
        except OSError:
            return False

    def set_torch(self, enabled: bool) -> bool:
        """Enable or disable continuous torch mode."""
        with self._lock:
            return self._write(1 if enabled else 0)

    def strobe_on(self) -> bool:
        """Turn flash LED on for photo capture."""
        with self._lock:
            return self._write(1)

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
    """VCM autofocus lens controller (dw9714) via V4L2 subdevice."""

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
    def find_lens_subdev() -> Optional[str]:
        """Dynamically locate the dw9714 V4L2 subdevice path."""
        for name_file in sorted(glob.glob("/sys/class/video4linux/v4l-subdev*/name")):
            try:
                with open(name_file, "r", encoding="utf-8") as fh:
                    name = fh.read().strip()
                if name.startswith("dw9714"):
                    dev_name = os.path.basename(os.path.dirname(name_file))
                    dev_path = f"/dev/{dev_name}"
                    if os.path.exists(dev_path):
                        return dev_path
            except OSError:
                continue
        return None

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
        """Read current raw focus_absolute value."""
        if not self.available or not self.subdev:
            return None
        with self._lock:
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
        """Set raw focus_absolute value clamped to [min_val, max_val]."""
        if not self.available or not self.subdev:
            return False
        clamped = max(self.min_val, min(self.max_val, int(value)))
        with self._lock:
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

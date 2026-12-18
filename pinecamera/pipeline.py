"""GStreamer camera pipeline: zero-freeze viewfinder, on-demand photo, AF sweep, and MP4 recording."""

from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import gi
import numpy as np
from PIL import Image, ImageOps
from PIL.TiffImagePlugin import IFDRational

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import GLib, Gst, GstVideo

from .color_calib import apply_color_pipeline, get_cv2, get_wb_label, get_wb_preview_hue
from .gps import GPSFix
from .hardware import (
    FOCUS_MODE_PRESETS,
    BatteryPowerMonitor,
    CameraInfo,
    FlashController,
    FocusController,
)

Gst.init(None)

PICTURES_DIR = "/home/mobian/Pictures/Camera"
VIDEOS_DIR = "/home/mobian/Videos/Camera"
SD_MOUNT_DIR = "/media/sd"


def get_sd_mount_dir() -> str:
    """Return configured SD card mount root."""
    over = os.environ.get("PINECAMERA_SD_DIR", "").strip()
    return over if over else SD_MOUNT_DIR


def is_sd_card_available(sd_root: Optional[str] = None) -> bool:
    """Return True when the SD card mount is mounted and writable."""
    if sd_root:
        return os.path.isdir(sd_root) and os.access(sd_root, os.W_OK)
    env_over = os.environ.get("PINECAMERA_SD_DIR", "").strip()
    if env_over:
        return os.path.isdir(env_over) and os.access(env_over, os.W_OK)
    return os.path.ismount(SD_MOUNT_DIR) and os.path.isdir(SD_MOUNT_DIR) and os.access(SD_MOUNT_DIR, os.W_OK)


def resolve_media_dirs(storage: str = "internal", sd_root: Optional[str] = None) -> tuple[str, str, bool]:
    """Return `(pictures_dir, videos_dir, using_sd)` based on selected storage."""
    if storage == "sd" and is_sd_card_available(sd_root):
        root = sd_root or get_sd_mount_dir()
        return (
            os.path.join(root, "Pictures", "Camera"),
            os.path.join(root, "Videos", "Camera"),
            True,
        )
    return (PICTURES_DIR, VIDEOS_DIR, False)


def get_config_path() -> str:
    """Return path to PineCamera's JSON configuration file."""
    over = os.environ.get("PINECAMERA_CONFIG_DIR", "").strip()
    if over:
        return os.path.join(over, "config.json")
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "pinecamera", "config.json")


def load_camera_config() -> dict:
    """Load persisted PineCamera settings safely."""
    path = get_config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    storage = data.get("storage", "internal")
    if storage not in ("internal", "sd"):
        storage = "internal"
    return {"storage": storage}


def save_camera_config(cfg: dict) -> None:
    """Persist PineCamera settings atomically."""
    path = get_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    payload = {"storage": "sd" if cfg.get("storage") == "sd" else "internal"}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)

ROTATING_FLIPS = {
    "clockwise",
    "counterclockwise",
    "upper-right-diagonal",
    "upper-left-diagonal",
}


class CameraPipeline:
    """Manages GStreamer PipeWire camera pipelines for preview, photo capture, and video."""

    def __init__(
        self,
        flash: FlashController,
        focus: FocusController,
        on_paintable: Optional[Callable[[object], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_stream_active: Optional[Callable[[CameraInfo], None]] = None,
        battery: Optional[BatteryPowerMonitor] = None,
    ) -> None:
        self.flash = flash
        self.focus = focus
        self.battery = battery or BatteryPowerMonitor()
        self.on_paintable = on_paintable
        self.on_error = on_error
        self.on_stream_active = on_stream_active

        self._lock = threading.RLock()
        self._op_lock = threading.Lock()
        self._op_gen: int = 0
        self._closing = threading.Event()
        self._pipeline: Optional[Gst.Pipeline] = None
        self._qb_src_pipeline: Optional[Gst.Pipeline] = None
        self._qb_thread: Optional[threading.Thread] = None
        self._qb_stop = threading.Event()
        self._qb_wb_gains: Optional[tuple[float, float]] = None
        self._qb_raw_req: Optional[threading.Event] = None
        self._qb_raw_frame: Optional[np.ndarray] = None
        self._used_direct_libcamera: bool = False
        self._bus_watch_id: Optional[int] = None
        self._crop_elem: Optional[Gst.Element] = None
        self._bal_elem: Optional[Gst.Element] = None
        self._sink_elem: Optional[Gst.Element] = None

        self.camera: Optional[CameraInfo] = None
        self.resolution: str = "1280x720"         # Selected still capture resolution
        self.preview_resolution: str = "1280x720" # Smooth live viewfinder resolution
        self.last_capture_note: str = ""
        # RK3399S RKISP1 caps ISP output at 2104x1560, so probing 4208x3120 wastes ~4s per session.
        self._native_4208_blocked: bool = True
        self._last_frame_color_applied: bool = False
        self.rotation_override: str = "auto"
        self.device_orientation: str = "normal"
        self.mirror_preview: bool = True
        self.zoom: float = 1.0
        self.brightness: float = 0.0  # -0.4 to +0.4 (maps exposure_ev for preview videobalance)
        self.contrast: float = 1.0    # 0.5 to 1.5
        self.saturation: float = 1.0  # 0.0 to 2.0
        self.hue: float = 0.0         # subtle preview hue tint matching WB preset

        self.wb_mode: str = "auto"
        self.exposure_ev: float = 0.0
        self.color_calibration: bool = True
        self.focus_mode: str = "auto"

        self.is_recording: bool = False
        self.recording_path: Optional[str] = None
        self._af_running: bool = False

        self._frame_seq: int = 0
        self._last_frame_monotonic: float = 0.0
        self._preview_started_at: float = 0.0
        self._stream_image_orientation: Optional[str] = None

    def get_effective_flip_method(
        self,
        camera: Optional[CameraInfo] = None,
        rotation_override: Optional[str] = None,
        device_orientation: Optional[str] = None,
        mirror_preview: Optional[bool] = None,
    ) -> str:
        """Compute active videoflip method for given parameters."""
        cam = camera or self.camera
        if not cam:
            return "none"
        rot = self.rotation_override if rotation_override is None else rotation_override
        orient = self.device_orientation if device_orientation is None else device_orientation
        mir = self.mirror_preview if mirror_preview is None else mirror_preview
        return cam.flip_method(rot, mir, orient)

    def _oriented_dimensions(self, camera: CameraInfo, width: int, height: int) -> tuple[int, int]:
        method = self.get_effective_flip_method(camera)
        if method in ROTATING_FLIPS:
            return height, width
        return width, height

    def _compute_crop_margins(self, out_w: int, out_h: int, zoom: float) -> tuple[int, int, int, int]:
        z = max(1.0, min(4.0, float(zoom)))
        if z <= 1.02:
            return 0, 0, 0, 0
        crop_w = int((out_w / z)) & ~1
        crop_h = int((out_h / z)) & ~1
        crop_w = max(64, crop_w)
        crop_h = max(64, crop_h)
        lr = max(0, (out_w - crop_w) // 2) & ~1
        tb = max(0, (out_h - crop_h) // 2) & ~1
        return tb, tb, lr, lr

    def notify_frame_rendered(self) -> None:
        """Record a rendered viewfinder frame event from gtk4paintablesink."""
        self._frame_seq += 1
        self._last_frame_monotonic = time.monotonic()

    @staticmethod
    def preview_resolution_for(still_res: str) -> str:
        """Match live viewfinder aspect ratio to the selected still resolution.

        Uses fast 1024x768 (4:3) for 4:3 stills so full-sensor FOV matches
        4:3 high-resolution captures (e.g. 4648x3496, 2584x1940, 2320x1744)
        without 16:9 sensor cropping, and 1280x720 for 16:9 stills.
        """
        try:
            w_s, h_s = still_res.lower().split("x", 1)
            w, h = int(w_s), int(h_s)
            if w > 0 and h > 0 and (w / h) < 1.55:
                return "1024x768"
        except (ValueError, AttributeError):
            pass
        return "1280x720"

    @staticmethod
    def camera_filename_tag(camera: Optional[CameraInfo]) -> str:
        """Return a clean filesystem-safe camera tag (e.g. imx519, imx376, imx371)."""
        raw = ""
        if camera is not None:
            raw = (camera.sensor or "").strip().lower()
            if not raw or raw in ("camera", "unknown"):
                raw = (camera.facing or "").strip().lower()
        tag = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "-" for ch in raw).strip("-_")
        return tag or "cam"

    @staticmethod
    def _is_qcom_softisp_sensor(camera: Optional[CameraInfo]) -> bool:
        if not camera:
            return False
        s = (camera.sensor or "").lower()
        return any(k in s for k in ("imx519", "imx376", "imx371")) or "cci_ac4a000" in (camera.node_name or "")

    @staticmethod
    def _uses_fullsensor_libcamera_preview(camera: Optional[CameraInfo]) -> bool:
        """OnePlus 6 front imx371 only exposes 4656x3496 in hardware.

        Requesting smaller sizes via PipeWire causes libcamera SimplePipeline
        SoftISP to center-crop (3.6x zoom) and zero out SwStatsCpu statistics
        (clamping AWB R/B gains to 4.0/4.0 -> purple tint). Streaming full
        4648x3496 via libcamerasrc and downscaling with videoscale fixes both.
        """
        if not camera or not camera.camera_path:
            return False
        return "imx371" in (camera.sensor or "").lower()

    @staticmethod
    def _fullfov_libcamera_mode(camera: Optional[CameraInfo]) -> Optional[tuple[int, int]]:
        """Return full-FOV 2x2 binned sensor mode for QCOM SoftISP rear sensors.

        Because libcamera SimplePipeline SoftISP has no hardware scaler, requesting
        1024x768 or 1280x720 via PipeWire center-crops the sensor (~2.3x zoom)
        instead of showing full FoV. Streaming the full-FOV binned sensor mode via
        libcamerasrc and downscaling with videoscale gives 30fps and 100% FoV match
        with 16MP / 5MP stills.
        """
        if not camera or not camera.camera_path:
            return None
        s = (camera.sensor or "").lower()
        if "imx519" in s:
            return (2320, 1744)
        if "imx376" in s:
            return (2584, 1940)
        return None

    @staticmethod
    def _sensor_orientation_videoflip(camera: CameraInfo) -> str:
        """Return GStreamer videoflip method equivalent to PipeWire's image-orientation tag."""
        return {
            270: "clockwise",
            90: "counterclockwise",
            180: "rotate-180",
        }.get(int(camera.sensor_rotation) % 360, "none")

    _QB_U8_NORM = np.arange(256, dtype=np.float32) / 255.0
    _QB_TO_LIN = np.power(_QB_U8_NORM, 2.2).astype(np.float32)
    _QB_LUT_CACHE: dict[int, np.ndarray] = {}

    @classmethod
    def _build_linear_gain_lut(cls, gain_lin: float, gamma: float = 2.2) -> np.ndarray:
        """Build (with caching) a 256-entry uint8 LUT applying a linear gain in gamma-encoded sRGB space."""
        key = int(round(float(gain_lin) * 100.0))
        if abs(gamma - 2.2) < 1e-3:
            cached = cls._QB_LUT_CACHE.get(key)
            if cached is not None:
                return cached
        lin = np.power(cls._QB_U8_NORM, gamma) * float(gain_lin)
        lut = np.clip(np.power(np.clip(lin, 0.0, 1.0), 1.0 / gamma) * 255.0 + 0.5, 0, 255).astype(np.uint8)
        if abs(gamma - 2.2) < 1e-3:
            if len(cls._QB_LUT_CACHE) > 256:
                cls._QB_LUT_CACHE.clear()
            cls._QB_LUT_CACHE[key] = lut
        return lut

    @classmethod
    def _estimate_imx371_wb_gains(
        cls,
        r_raw: np.ndarray,
        g_raw: np.ndarray,
        b_raw: np.ndarray,
        prev_gains: Optional[tuple[float, float]] = None,
        alpha: float = 0.25,
    ) -> tuple[float, float]:
        """Estimate smooth linear-domain R/B white-balance gains from bright non-clipped pixels."""
        r_lin = cls._QB_TO_LIN[r_raw[::4, ::4]]
        g_lin = cls._QB_TO_LIN[g_raw[::4, ::4]]
        b_lin = cls._QB_TO_LIN[b_raw[::4, ::4]]
        luma = 0.299 * r_lin + 0.587 * g_lin + 0.114 * b_lin
        lo = float(np.percentile(luma, 60))
        mask = (luma >= max(lo, 0.01)) & (luma < 0.95)
        if int(mask.sum()) < 64:
            mask = np.ones_like(luma, dtype=bool)
        rm = float(r_lin[mask].mean())
        gm = float(g_lin[mask].mean())
        bm = float(b_lin[mask].mean())
        g_r = float(np.clip(gm / max(rm, 1e-4), 0.7, 3.0))
        g_b = float(np.clip(gm / max(bm, 1e-4), 0.7, 3.0))
        if prev_gains is not None:
            g_r = prev_gains[0] * (1.0 - alpha) + g_r * alpha
            g_b = prev_gains[1] * (1.0 - alpha) + g_b * alpha
        return g_r, g_b

    @classmethod
    def _decode_imx371_quad_bayer_preview(
        cls,
        frame_arr: np.ndarray,
        *,
        is_bgr: bool = True,
        prev_gains: Optional[tuple[float, float]] = None,
        update_wb: bool = True,
    ) -> tuple[np.ndarray, tuple[float, float]]:
        """Extract true-color 1160x872 RGB preview from DebayerCpu's Quad-Bayer imx371 output.

        OnePlus 6's imx371 outputs 2x2 Quad-Bayer (RRGG/RRGG/GGBB/GGBB) while declaring
        SRGGB10. libcamera DebayerCpu demosaics it as 1x1 RGGB (producing monochrome output),
        but preserves every raw site unmixed in its matching passthrough channel:
        even-even positions in the Red channel carry pure R (0,0), Gr (0,2), Gb (2,0), B (2,2).
        """
        r_ch = 2 if is_bgr else 0
        h, w = frame_arr.shape[:2]
        out_h = min(872, h // 4)
        out_w = min(1160, w // 4)
        eh = out_h * 4
        ew = out_w * 4
        r_raw = frame_arr[0:eh:4, 0:ew:4, r_ch]
        g_raw = (
            (frame_arr[0:eh:4, 2:ew:4, r_ch].astype(np.uint16) + frame_arr[2:eh:4, 0:ew:4, r_ch].astype(np.uint16))
            >> 1
        ).astype(np.uint8)
        b_raw = frame_arr[2:eh:4, 2:ew:4, r_ch]
        if update_wb or prev_gains is None:
            g_r, g_b = cls._estimate_imx371_wb_gains(r_raw, g_raw, b_raw, prev_gains=prev_gains)
        else:
            g_r, g_b = prev_gains
        lut_r = cls._build_linear_gain_lut(g_r)
        lut_b = cls._build_linear_gain_lut(g_b)
        rgb = np.empty((out_h, out_w, 3), dtype=np.uint8)
        rgb[:, :, 0] = lut_r[r_raw]
        rgb[:, :, 1] = g_raw
        rgb[:, :, 2] = lut_b[b_raw]
        return rgb, (g_r, g_b)

    @classmethod
    def _decode_imx371_quad_bayer_still(cls, frame_arr: np.ndarray, *, is_bgr: bool = False) -> np.ndarray:
        """Decode full 4648x3496 imx371 Quad-Bayer output into a 2324x1748 true-color RGB still."""
        cv2 = get_cv2()
        r_ch = 2 if is_bgr else 0
        b_ch = 0 if is_bgr else 2
        h = (frame_arr.shape[0] // 4) * 4
        w = (frame_arr.shape[1] // 4) * 4
        cropped = frame_arr[:h, :w]
        # Average the two matched passthrough Bayer planes (R@(0,0) and B@(1,1)) to cut read noise
        bayer_rggb = (
            (cropped[0::2, 0::2, r_ch].astype(np.uint16) + cropped[1::2, 1::2, b_ch].astype(np.uint16)) >> 1
        ).astype(np.uint8)
        dem = cv2.cvtColor(bayer_rggb, cv2.COLOR_BayerBG2RGB)
        g_r, g_b = cls._estimate_imx371_wb_gains(dem[:, :, 0], dem[:, :, 1], dem[:, :, 2])
        lut_r = cls._build_linear_gain_lut(g_r)
        lut_b = cls._build_linear_gain_lut(g_b)
        out = np.empty_like(dem)
        out[:, :, 0] = lut_r[dem[:, :, 0]]
        out[:, :, 1] = dem[:, :, 1]
        out[:, :, 2] = lut_b[dem[:, :, 2]]
        hsv = cv2.cvtColor(out, cv2.COLOR_RGB2HSV)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1].astype(np.float32) * 1.12, 0, 255).astype(np.uint8)
        return np.ascontiguousarray(cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB))

    @classmethod
    def _src_caps_for(
        cls,
        camera: CameraInfo,
        w: int,
        h: int,
        fps: Optional[int] = None,
    ) -> str:
        """Build PipeWire/libcamera caps; allow SoftISP 8-16px border trim (e.g. imx519 1272x720)."""
        fps_part = f",framerate={fps}/1" if fps is not None else ""
        if cls._is_qcom_softisp_sensor(camera):
            w_min = max(160, w - 16)
            h_min = max(120, h - 8)
            return f"video/x-raw,format=RGBA,width=[{w_min},{w}],height=[{h_min},{h}]{fps_part}"
        return f"video/x-raw,width={w},height={h}{fps_part}"

    def start_preview(
        self,
        camera: CameraInfo,
        resolution: Optional[str] = None,
        rotation_override: Optional[str] = None,
        mirror_preview: Optional[bool] = None,
        device_orientation: Optional[str] = None,
    ) -> None:
        """Start (or restart) streamlined single-branch live viewfinder pipeline."""
        with self._lock:
            self._closing.clear()
            self._stop_locked()
            self.camera = camera
            if resolution and resolution in camera.supported_resolutions:
                self.resolution = resolution
            elif self.resolution not in camera.supported_resolutions:
                self.resolution = camera.default_resolution
            if rotation_override is not None:
                self.rotation_override = rotation_override
            if mirror_preview is not None:
                self.mirror_preview = mirror_preview
            if device_orientation is not None:
                self.device_orientation = device_orientation

            fullfov_mode = self._fullfov_libcamera_mode(camera)
            if self._uses_fullsensor_libcamera_preview(camera):
                self.preview_resolution = "1160x872"
                w, h = 1160, 872
                flip_method = self.get_effective_flip_method(camera)
                out_w, out_h = self._oriented_dimensions(camera, w, h)
                top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)
                orient_flip = self._sensor_orientation_videoflip(camera)
                orient_stage = f"videoflip method={orient_flip} ! " if orient_flip != "none" else ""
                pipe_desc = (
                    f'appsrc name=qbsrc is-live=true format=time do-timestamp=true block=false max-bytes=9000000 '
                    f'caps="video/x-raw,format=RGB,width={w},height={h},framerate=10/1" ! '
                    f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} hue={self.hue:.3f} ! '
                    f'videoflip name=flip method={flip_method} ! '
                    f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
                    f'{orient_stage}'
                    f'videoconvert ! '
                    f'gtk4paintablesink name=sink sync=false qos=false enable-last-sample=true'
                )
                qb_cam_path: Optional[str] = camera.camera_path
                self._used_direct_libcamera = True
            elif fullfov_mode is not None:
                qb_cam_path = None
                self.preview_resolution = self.preview_resolution_for(self.resolution)
                w, h = map(int, self.preview_resolution.split("x"))
                src_w, src_h = fullfov_mode
                flip_method = self.get_effective_flip_method(camera)
                out_w, out_h = self._oriented_dimensions(camera, w, h)
                top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)
                orient_flip = self._sensor_orientation_videoflip(camera)
                orient_stage = f"videoflip method={orient_flip} ! " if orient_flip != "none" else ""
                # Match 16:9 stills with a horizontal full-width top/bottom crop before scaling;
                # for 4:3 stills (including 16MP 4648x3496) keep 100% uncropped full sensor FoV.
                aspect_crop_stage = ""
                if (w / h) > 1.55:
                    crop_h = max(120, int(round(src_w * h / w)) & ~1)
                    tb_ar = max(0, (src_h - crop_h) // 2) & ~1
                    if tb_ar > 0:
                        aspect_crop_stage = f"videocrop top={tb_ar} bottom={tb_ar} ! "
                pipe_desc = (
                    f'libcamerasrc camera-name="{camera.camera_path}" name=src ! '
                    f'video/x-raw,format=RGBA,width=[{src_w - 16},{src_w}],height=[{src_h - 8},{src_h}] ! '
                    f'{aspect_crop_stage}'
                    f'videoscale method=0 ! video/x-raw,format=RGBA,width={w},height={h} ! '
                    f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} hue={self.hue:.3f} ! '
                    f'videoflip name=flip method={flip_method} ! '
                    f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
                    f'{orient_stage}'
                    f'videoconvert ! '
                    f'gtk4paintablesink name=sink sync=false qos=false enable-last-sample=true'
                )
                self._used_direct_libcamera = True
            else:
                qb_cam_path = None
                self._used_direct_libcamera = False
                self.preview_resolution = self.preview_resolution_for(self.resolution)
                w, h = map(int, self.preview_resolution.split("x"))
                fps = self.battery.recommended_preview_fps()
                flip_method = self.get_effective_flip_method(camera)
                out_w, out_h = self._oriented_dimensions(camera, w, h)
                top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)

                src_caps = self._src_caps_for(camera, w, h)
                rate_stage = ""
                if not self._is_qcom_softisp_sensor(camera):
                    rate_caps = self._src_caps_for(camera, w, h, fps=fps)
                    rate_stage = f"videorate drop-only=true ! {rate_caps} ! "
                pipe_desc = (
                    f'pipewiresrc target-object="{camera.node_name}" do-timestamp=true name=src ! '
                    f'{src_caps} ! '
                    f'{rate_stage}'
                    f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} hue={self.hue:.3f} ! '
                    f'videoflip name=flip method={flip_method} ! '
                    f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
                    f'videoconvert ! '
                    f'gtk4paintablesink name=sink sync=false qos=false enable-last-sample=true'
                )

            self._frame_seq = 0
            self._last_frame_monotonic = time.monotonic()
            self._preview_started_at = self._last_frame_monotonic
            self._stream_image_orientation = None
            self._launch_pipeline(pipe_desc, qb_camera_path=qb_cam_path)

    def start_preview_async(
        self,
        camera: CameraInfo,
        resolution: Optional[str] = None,
        rotation_override: Optional[str] = None,
        mirror_preview: Optional[bool] = None,
        device_orientation: Optional[str] = None,
        on_done: Optional[Callable[[Optional[Exception]], None]] = None,
    ) -> None:
        """Tear down old pipeline off-thread, then launch new gtk4paintablesink pipeline on GTK main thread."""
        with self._op_lock:
            self._op_gen += 1
            my_gen = self._op_gen

        def _finish_on_main() -> bool:
            with self._op_lock:
                if my_gen != self._op_gen:
                    return False
            if not self._lock.acquire(blocking=False):
                # Avoid blocking GTK main thread if a worker still holds _lock; retry shortly
                GLib.timeout_add(30, _finish_on_main)
                return False
            err: Optional[Exception] = None
            try:
                with self._op_lock:
                    if my_gen != self._op_gen:
                        return False
                self.start_preview(
                    camera,
                    resolution=resolution,
                    rotation_override=rotation_override,
                    mirror_preview=mirror_preview,
                    device_orientation=device_orientation,
                )
            except Exception as exc:
                err = exc
            finally:
                self._lock.release()
            if on_done:
                on_done(err)
            return False

        def _worker() -> None:
            # Short coalesce window so rapid resolution/orientation changes skip intermediate pipelines
            time.sleep(0.03)
            with self._lock:
                with self._op_lock:
                    if my_gen != self._op_gen:
                        return
                was_running = self._pipeline is not None
                self._stop_locked()
                if was_running:
                    time.sleep(0.28)
            GLib.idle_add(_finish_on_main)

        threading.Thread(target=_worker, daemon=True).start()

    def set_still_resolution_async(
        self,
        camera: CameraInfo,
        resolution: str,
        on_done: Optional[Callable[[Optional[Exception]], None]] = None,
    ) -> None:
        """Update still capture resolution; restart preview only when aspect ratio changes."""
        if resolution in camera.supported_resolutions:
            self.resolution = resolution
        else:
            self.resolution = camera.default_resolution

        target_preview = (
            "1160x872"
            if self._uses_fullsensor_libcamera_preview(camera)
            else self.preview_resolution_for(self.resolution)
        )
        if self._pipeline is None or self.camera != camera or target_preview != self.preview_resolution:
            self.start_preview_async(camera, resolution=self.resolution, on_done=on_done)
            return

        if on_done:
            on_done(None)

    def _start_quad_bayer_bridge_locked(
        self,
        camera_path: str,
        owner_pipe: Gst.Pipeline,
        launched_gen: int,
    ) -> None:
        """Start libcamerasrc -> Quad-Bayer color decoder -> appsrc feeder for imx371."""
        qbsrc = owner_pipe.get_by_name("qbsrc")
        if qbsrc is None:
            return
        src_desc = (
            f'libcamerasrc camera-name="{camera_path}" name=libsrc ! '
            f'video/x-raw,format=BGR,width=[4640,4656],height=[3488,3496] ! '
            f'appsink name=qbsink max-buffers=1 drop=true sync=false'
        )
        src_pipe = Gst.parse_launch(src_desc)
        qbsink = src_pipe.get_by_name("qbsink")
        src_bus = src_pipe.get_bus()
        stop_ev = threading.Event()
        self._qb_stop = stop_ev
        self._qb_src_pipeline = src_pipe
        self._qb_wb_gains = None
        src_pipe.set_state(Gst.State.PLAYING)

        def _feeder() -> None:
            gains: Optional[tuple[float, float]] = None
            frame_idx = 0
            while not stop_ev.is_set() and not self._closing.is_set():
                if self._op_gen != launched_gen:
                    break
                smp = qbsink.emit("try-pull-sample", 150 * Gst.MSECOND)
                if smp is None:
                    if src_bus is not None:
                        msg = src_bus.pop_filtered(Gst.MessageType.ERROR)
                        if msg is not None:
                            err, dbg = msg.parse_error()
                            if self.on_error and self._op_gen == launched_gen and not stop_ev.is_set():
                                self.on_error(f"{err.message} ({dbg})" if dbg else err.message)
                            break
                    continue
                try:
                    vi = GstVideo.VideoInfo.new_from_caps(smp.get_caps())
                    buf = smp.get_buffer()
                    if not vi or not buf or vi.height <= 0 or vi.width <= 0:
                        continue
                    ok_map, mi = buf.map(Gst.MapFlags.READ)
                    if not ok_map:
                        continue
                    try:
                        h, w = vi.height, vi.width
                        stride = len(mi.data) // h
                        if stride < w * 3:
                            continue
                        raw = np.frombuffer(mi.data, dtype=np.uint8)[: h * stride].reshape((h, stride))
                        bgr = raw[:, : w * 3].reshape((h, w, 3))
                        req = self._qb_raw_req
                        if req is not None:
                            self._qb_raw_req = None
                            self._qb_raw_frame = bgr.copy()
                            req.set()
                        rgb, gains = self._decode_imx371_quad_bayer_preview(
                            bgr,
                            is_bgr=True,
                            prev_gains=gains,
                            update_wb=(frame_idx < 3 or (frame_idx % 3 == 0)),
                        )
                        frame_idx += 1
                        self._qb_wb_gains = gains
                        out_bytes = rgb.tobytes()
                    finally:
                        buf.unmap(mi)
                finally:
                    smp = None
                if stop_ev.is_set() or self._op_gen != launched_gen:
                    break
                gbuf = Gst.Buffer.new_wrapped(out_bytes)
                flow = qbsrc.emit("push-buffer", gbuf)
                if flow != Gst.FlowReturn.OK:
                    break

        t = threading.Thread(target=_feeder, daemon=True)
        self._qb_thread = t
        t.start()

    def _grab_live_imx371_full_frame(self, timeout: float = 1.5) -> Optional[np.ndarray]:
        """Grab the next full-sensor 4648x3496 BGR frame directly from the active imx371 bridge."""
        t = self._qb_thread
        if self._qb_src_pipeline is None or t is None or not t.is_alive():
            return None
        ev = threading.Event()
        self._qb_raw_frame = None
        self._qb_raw_req = ev
        if ev.wait(timeout=timeout):
            frame = self._qb_raw_frame
            self._qb_raw_frame = None
            return frame
        self._qb_raw_req = None
        return None

    def _launch_pipeline(
        self,
        pipe_desc: str,
        async_play: bool = True,
        qb_camera_path: Optional[str] = None,
    ) -> None:
        pipe = Gst.parse_launch(pipe_desc)
        self._pipeline = pipe
        self._crop_elem = pipe.get_by_name("crop")
        self._bal_elem = pipe.get_by_name("bal")
        self._sink_elem = pipe.get_by_name("sink")

        if self._sink_elem and self.on_paintable:
            paintable = self._sink_elem.get_property("paintable")
            self.on_paintable(paintable)

        bus = pipe.get_bus()
        bus.add_signal_watch()
        launched_gen = self._op_gen
        self._bus_watch_id = bus.connect("message", self._on_bus_message, pipe, launched_gen)
        if async_play and GLib.MainContext.default().is_owner():
            def _play() -> None:
                started_cam: Optional[CameraInfo] = None
                with self._lock:
                    if self._pipeline is pipe and self._op_gen == launched_gen:
                        pipe.set_state(Gst.State.PLAYING)
                        if qb_camera_path:
                            self._start_quad_bayer_bridge_locked(qb_camera_path, pipe, launched_gen)
                        started_cam = self.camera
                if started_cam is not None and self.on_stream_active:
                    self.on_stream_active(started_cam)

            threading.Thread(target=_play, daemon=True).start()
        else:
            pipe.set_state(Gst.State.PLAYING)
            if qb_camera_path:
                self._start_quad_bayer_bridge_locked(qb_camera_path, pipe, launched_gen)
            if self.camera is not None and self.on_stream_active:
                self.on_stream_active(self.camera)

    def _on_bus_message(self, _bus: Gst.Bus, msg: Gst.Message, owner_pipe: Gst.Pipeline, launched_gen: int) -> None:
        if self._pipeline is not owner_pipe or self._op_gen != launched_gen:
            return
        if msg.type == Gst.MessageType.TAG:
            tags = msg.parse_tag()
            ok, orient = tags.get_string("image-orientation")
            if ok and orient in ("rotate-0", "rotate-90", "rotate-180", "rotate-270"):
                self._stream_image_orientation = orient
            return
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            if self.on_error:
                self.on_error(f"{err.message} ({dbg})" if dbg else err.message)

    def get_display_image_orientation(self, camera: Optional[CameraInfo] = None) -> str:
        """Return the PipeWire image-orientation tag that gtk4paintablesink applies on top of videoflip."""
        if self._stream_image_orientation in ("rotate-0", "rotate-90", "rotate-180", "rotate-270"):
            return self._stream_image_orientation
        cam = camera or self.camera
        if not cam:
            return "rotate-0"
        return {
            270: "rotate-90",
            90: "rotate-270",
            180: "rotate-180",
        }.get(int(cam.sensor_rotation) % 360, "rotate-0")

    @staticmethod
    def apply_image_orientation_pil(img: Image.Image, image_orientation: str) -> Image.Image:
        """Rotate a PIL image to match gtk4paintablesink's automatic image-orientation transform."""
        if image_orientation == "rotate-90":
            return img.transpose(Image.Transpose.ROTATE_270)
        if image_orientation == "rotate-270":
            return img.transpose(Image.Transpose.ROTATE_90)
        if image_orientation == "rotate-180":
            return img.transpose(Image.Transpose.ROTATE_180)
        return img

    @staticmethod
    def _extract_rgb_from_sample(sample: Gst.Sample) -> Optional[tuple[bytes, int, int, float]]:
        """Extract contiguous RGB24 bytes from a Gst.Sample (last-sample)."""
        if not sample:
            return None
        caps = sample.get_caps()
        buf = sample.get_buffer()
        if not caps or not buf:
            return None

        vi = GstVideo.VideoInfo.new_from_caps(caps)
        if not vi or vi.width <= 0 or vi.height <= 0:
            return None
        w, h = vi.width, vi.height
        stride = vi.stride[0]
        fmt = vi.finfo.name

        ok_map, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok_map:
            return None
        try:
            if fmt in ("RGBx", "RGBA", "BGRx", "BGRA"):
                bpp = 4
            elif fmt in ("RGB", "BGR"):
                bpp = 3
            else:
                return None

            raw = np.frombuffer(mapinfo.data, dtype=np.uint8)
            needed = (h - 1) * stride + w * bpp
            if raw.size < needed:
                return None

            rows = raw[: h * stride].reshape((h, stride))
            pixels = rows[:, : w * bpp].reshape((h, w, bpp))
            if fmt in ("RGBx", "RGBA"):
                rgb = pixels[:, :, :3]
            elif fmt in ("BGRx", "BGRA"):
                rgb = pixels[:, :, 2::-1]
            elif fmt == "BGR":
                rgb = pixels[:, :, ::-1]
            else:
                rgb = pixels
            return np.ascontiguousarray(rgb).tobytes(), w, h, time.monotonic()
        finally:
            buf.unmap(mapinfo)

    @staticmethod
    def _reset_qcom_camss_media_links() -> None:
        """Reset non-immutable /dev/media0 links after direct libcamerasrc use so PipeWire won't hit EBUSY."""
        if not os.path.exists("/dev/media0"):
            return
        mc = shutil.which("media-ctl")
        if not mc:
            return
        try:
            subprocess.run(
                [mc, "-d", "/dev/media0", "-r"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                check=False,
            )
        except Exception:
            pass

    def _stop_locked(self) -> None:
        """Stop active pipeline assuming self._lock is held."""
        had_direct_lc = self._used_direct_libcamera or (self._qb_src_pipeline is not None)
        self._used_direct_libcamera = False
        self._qb_stop.set()
        if self._qb_src_pipeline is not None:
            try:
                self._qb_src_pipeline.set_state(Gst.State.NULL)
                self._qb_src_pipeline.get_state(1 * Gst.SECOND)
            except Exception:
                pass
            self._qb_src_pipeline = None
        if self._qb_thread is not None:
            t = self._qb_thread
            self._qb_thread = None
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.0)
        if self._pipeline:
            bus = self._pipeline.get_bus()
            if bus and self._bus_watch_id is not None:
                try:
                    bus.disconnect(self._bus_watch_id)
                except Exception:
                    pass
                self._bus_watch_id = None
                try:
                    bus.remove_signal_watch()
                except Exception:
                    pass
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline.get_state(1 * Gst.SECOND)
            bus = None
            self._pipeline = None
        self._crop_elem = None
        self._bal_elem = None
        self._sink_elem = None
        gc.collect()
        if had_direct_lc:
            self._reset_qcom_camss_media_links()

    def stop(self) -> None:
        """Cancel pending async transitions and tear down the active GStreamer pipeline safely."""
        self._closing.set()
        with self._op_lock:
            self._op_gen += 1
        acquired = self._lock.acquire(timeout=1.5)
        try:
            if acquired:
                self._stop_locked()
            else:
                pipe = self._pipeline
                if pipe is not None:
                    try:
                        pipe.set_state(Gst.State.NULL)
                    except Exception:
                        pass
        finally:
            if acquired:
                self._lock.release()

    def pause_preview_async(self) -> None:
        """Pause live viewfinder pipeline off-thread without marking the pipeline as closing."""
        with self._op_lock:
            self._op_gen += 1

        def _pause() -> None:
            with self._lock:
                self._stop_locked()

        threading.Thread(target=_pause, daemon=True).start()

    def set_zoom(self, zoom: float) -> float:
        """Update digital zoom live via videocrop on the active viewfinder resolution."""
        self.zoom = max(1.0, min(4.0, float(zoom)))
        if self._crop_elem and self.camera:
            w, h = map(int, self.preview_resolution.split("x"))
            out_w, out_h = self._oriented_dimensions(self.camera, w, h)
            top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)
            self._crop_elem.set_property("top", top)
            self._crop_elem.set_property("bottom", bottom)
            self._crop_elem.set_property("left", left)
            self._crop_elem.set_property("right", right)
        return self.zoom

    def set_image_adjustments(
        self,
        brightness: Optional[float] = None,
        contrast: Optional[float] = None,
        saturation: Optional[float] = None,
        hue: Optional[float] = None,
    ) -> None:
        """Update live brightness/contrast/saturation/hue via videobalance."""
        if brightness is not None:
            self.brightness = max(-0.5, min(0.5, float(brightness)))
        if contrast is not None:
            self.contrast = max(0.3, min(2.0, float(contrast)))
        if saturation is not None:
            self.saturation = max(0.0, min(2.0, float(saturation)))
        if hue is not None:
            self.hue = max(-1.0, min(1.0, float(hue)))
        if self._bal_elem:
            self._bal_elem.set_property("brightness", self.brightness)
            self._bal_elem.set_property("contrast", self.contrast)
            self._bal_elem.set_property("saturation", self.saturation)
            self._bal_elem.set_property("hue", self.hue)

    def set_exposure_ev(self, ev: float) -> float:
        """Set exposure compensation EV [-2.0, +2.0] and update live preview brightness."""
        self.exposure_ev = max(-2.0, min(2.0, float(ev)))
        preview_br = max(-0.35, min(0.35, self.exposure_ev * 0.14))
        self.set_image_adjustments(brightness=preview_br)
        return self.exposure_ev

    def set_white_balance(self, wb_mode: str) -> str:
        """Set white balance preset key and update subtle preview tint."""
        self.wb_mode = wb_mode or "auto"
        self.set_image_adjustments(hue=get_wb_preview_hue(self.wb_mode))
        return self.wb_mode

    def set_color_calibration(self, enabled: bool) -> bool:
        """Enable or disable ColorChecker-derived IMX258 CCM calibration on captures."""
        self.color_calibration = bool(enabled)
        return self.color_calibration

    def set_focus_mode(self, mode: str) -> str:
        """Set active focus sweep preset mode ('auto', 'macro', 'documents')."""
        self.focus_mode = mode if mode in FOCUS_MODE_PRESETS else "auto"
        return self.focus_mode

    def get_latest_frame_now(self) -> Optional[tuple[bytes, int, int, float]]:
        """Non-blocking snapshot of the sink's current last-sample as RGB."""
        if self._closing.is_set():
            return None
        if not self._lock.acquire(blocking=False):
            return None
        try:
            sink = self._sink_elem
            if not sink or self._pipeline is None:
                return None
            sample = sink.get_property("last-sample")
            return self._extract_rgb_from_sample(sample) if sample else None
        finally:
            self._lock.release()

    def get_latest_frame(
        self,
        min_timestamp: float = 0.0,
        timeout: float = 2.5,
    ) -> Optional[tuple[bytes, int, int, float]]:
        """Wait for and extract an RGB frame from gtk4paintablesink's last-sample."""
        deadline = time.monotonic() + timeout
        start_seq = self._frame_seq
        while time.monotonic() < deadline:
            sink = self._sink_elem
            if not sink:
                return None
            sample = sink.get_property("last-sample")
            if sample is not None:
                if min_timestamp <= 0.0 or self._last_frame_monotonic >= min_timestamp or self._frame_seq > start_seq:
                    extracted = self._extract_rgb_from_sample(sample)
                    if extracted is not None:
                        return extracted
            time.sleep(0.03)
        return self.get_latest_frame_now()

    @staticmethod
    def _deg_to_dms_rationals(decimal_deg: float) -> tuple[IFDRational, IFDRational, IFDRational]:
        val = abs(float(decimal_deg))
        deg = int(val)
        rem_min = (val - deg) * 60.0
        minutes = int(rem_min)
        seconds = (rem_min - minutes) * 60.0
        sec_num = round(seconds * 10000)
        if sec_num >= 600000:
            sec_num = 0
            minutes += 1
        if minutes >= 60:
            minutes = 0
            deg += 1
        return (
            IFDRational(deg, 1),
            IFDRational(minutes, 1),
            IFDRational(sec_num, 10000),
        )

    @classmethod
    def build_gps_ifd(cls, gps_fix: GPSFix) -> dict[int, object]:
        """Build an EXIF 0x8825 GPS IFD dictionary from a GPSFix."""
        gm = time.gmtime(gps_fix.timestamp_utc)
        gps_ifd: dict[int, object] = {
            0: b"\x02\x03\x00\x00",
            1: "N" if gps_fix.latitude >= 0 else "S",
            2: cls._deg_to_dms_rationals(gps_fix.latitude),
            3: "E" if gps_fix.longitude >= 0 else "W",
            4: cls._deg_to_dms_rationals(gps_fix.longitude),
            7: (
                IFDRational(gm.tm_hour, 1),
                IFDRational(gm.tm_min, 1),
                IFDRational(gm.tm_sec, 1),
            ),
            29: time.strftime("%Y:%m:%d", gm),
        }
        if gps_fix.altitude is not None:
            gps_ifd[5] = 0 if gps_fix.altitude >= 0 else 1
            gps_ifd[6] = IFDRational(round(abs(gps_fix.altitude) * 100), 100)
        if gps_fix.accuracy is not None and gps_fix.accuracy >= 0:
            gps_ifd[31] = IFDRational(round(gps_fix.accuracy * 100), 100)
        return gps_ifd

    def _restore_preview_on_main(self, cam: CameraInfo, *, wait: bool = True) -> None:
        """Restore live preview, dispatching to GTK main thread if called from a worker."""
        if self._closing.is_set():
            return
        if GLib.MainContext.default().is_owner():
            self.start_preview(cam)
            return
        restored = threading.Event()

        def _restore() -> bool:
            try:
                if not self._closing.is_set():
                    self.start_preview(cam)
            finally:
                restored.set()
            return False

        GLib.idle_add(_restore)
        if not wait:
            return
        while not restored.wait(timeout=0.1):
            if self._closing.is_set():
                return

    @staticmethod
    def _apply_flip_crop_balance(
        rgb: np.ndarray,
        flip_method: str,
        zoom: float,
        brightness: float,
        contrast: float,
        saturation: float,
    ) -> np.ndarray:
        """Apply videoflip, digital zoom crop, and brightness/contrast/saturation to an RGB array."""
        if flip_method == "rotate-180":
            out = np.rot90(rgb, k=2)
        elif flip_method == "clockwise":
            out = np.rot90(rgb, k=3)
        elif flip_method == "counterclockwise":
            out = np.rot90(rgb, k=1)
        elif flip_method == "horizontal-flip":
            out = np.fliplr(rgb)
        elif flip_method == "vertical-flip":
            out = np.flipud(rgb)
        elif flip_method == "upper-left-diagonal":
            out = np.transpose(rgb, (1, 0, 2))
        elif flip_method == "upper-right-diagonal":
            out = np.rot90(np.fliplr(rgb), k=3)
        else:
            out = rgb

        z = max(1.0, min(4.0, float(zoom)))
        if z > 1.02:
            h, w = out.shape[:2]
            crop_w = max(64, int(w / z) & ~1)
            crop_h = max(64, int(h / z) & ~1)
            lr = max(0, (w - crop_w) // 2) & ~1
            tb = max(0, (h - crop_h) // 2) & ~1
            out = out[tb : h - tb, lr : w - lr]

        if (
            abs(brightness) > 1e-3
            or abs(contrast - 1.0) > 1e-3
            or abs(saturation - 1.0) > 1e-3
        ):
            f = out.astype(np.float32) * (1.0 / 255.0)
            if abs(saturation - 1.0) > 1e-3:
                luma = f[:, :, 0:1] * 0.299 + f[:, :, 1:2] * 0.587 + f[:, :, 2:3] * 0.114
                f = luma + float(saturation) * (f - luma)
            if abs(contrast - 1.0) > 1e-3 or abs(brightness) > 1e-3:
                f = (f - 0.5) * float(contrast) + 0.5 + float(brightness)
            out = np.clip(f * 255.0, 0.0, 255.0).astype(np.uint8)

        return np.ascontiguousarray(out)

    @staticmethod
    def _merge_frames_to_full_res(
        frames: list[np.ndarray],
        target_w: int = 4208,
        target_h: int = 3120,
        upscale: bool = True,
    ) -> np.ndarray:
        """Align a native burst via 4x-downscaled phase correlation, denoise-merge, and optionally upscale."""
        cv2 = get_cv2()
        if not frames:
            raise ValueError("No frames supplied for full-resolution merge")
        base_h, base_w = frames[0].shape[:2]
        if len(frames) == 1:
            merged_base = frames[0]
        else:
            small_w = max(64, base_w // 4)
            small_h = max(64, base_h // 4)
            ref_gray = cv2.cvtColor(
                cv2.resize(frames[0], (small_w, small_h), interpolation=cv2.INTER_AREA),
                cv2.COLOR_RGB2GRAY,
            ).astype(np.float32)
            acc = frames[0].astype(np.float32)
            count = 1
            for frm in frames[1:]:
                if frm.shape[:2] != (base_h, base_w):
                    continue
                gray = cv2.cvtColor(
                    cv2.resize(frm, (small_w, small_h), interpolation=cv2.INTER_AREA),
                    cv2.COLOR_RGB2GRAY,
                ).astype(np.float32)
                (sdx, sdy), _resp = cv2.phaseCorrelate(ref_gray, gray)
                dx, dy = sdx * 4.0, sdy * 4.0
                if abs(dx) < 16.0 and abs(dy) < 16.0:
                    mat = np.float32([[1.0, 0.0, -dx], [0.0, 1.0, -dy]])
                    aligned = cv2.warpAffine(
                        frm,
                        mat,
                        (base_w, base_h),
                        flags=cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_REPLICATE,
                    )
                    acc += aligned.astype(np.float32)
                    count += 1
            merged_base = np.clip(acc / float(count), 0.0, 255.0).astype(np.uint8)

        if not upscale:
            return np.ascontiguousarray(merged_base)
        if (base_w, base_h) != (target_w, target_h):
            upscaled = cv2.resize(merged_base, (target_w, target_h), interpolation=cv2.INTER_CUBIC)
        else:
            upscaled = merged_base
        blur = cv2.GaussianBlur(upscaled, (0, 0), 1.0)
        sharp = cv2.addWeighted(upscaled, 1.25, blur, -0.25, 0)
        return np.ascontiguousarray(sharp)

    @staticmethod
    def _unpack_nv12_file(path: str, width: int, height: int, meta: dict) -> Optional[np.ndarray]:
        stride_y = int(meta.get("stride_y") or width)
        stride_uv = int(meta.get("stride_uv") or stride_y)
        off_y = int(meta.get("off_y") or 0)
        off_uv = int(meta.get("off_uv") or (stride_y * height))

        raw = np.fromfile(path, dtype=np.uint8)
        need_uv_end = off_uv + (height // 2 - 1) * stride_uv + width
        if raw.size < need_uv_end:
            return None

        uv_rows = height // 2
        if stride_y == width and stride_uv == width and off_y == 0 and off_uv == width * height:
            y_plane = raw[: width * height].reshape((height, width))
            uv_plane = raw[width * height : width * height + uv_rows * width].reshape((uv_rows, width)).copy()
        else:
            y_plane = raw[off_y : off_y + height * stride_y].reshape((height, stride_y))[:, :width]
            uv_plane = raw[off_uv : off_uv + uv_rows * stride_uv].reshape((uv_rows, stride_uv))[:, :width].copy()

        # Repair RKISP1 unaligned-width DMA zero-UV dashes (U<14 & V<14 -> green streaks in RGB)
        bad_chroma = (uv_plane[:, 0::2] < 14) & (uv_plane[:, 1::2] < 14)
        if uv_rows >= 2 and np.any(bad_chroma):
            uv_up = np.empty_like(uv_plane)
            uv_up[0] = uv_plane[1]
            uv_up[1:] = uv_plane[:-1]
            uv_dn = np.empty_like(uv_plane)
            uv_dn[-1] = uv_plane[-2]
            uv_dn[:-1] = uv_plane[1:]
            uv_interp = ((uv_up.astype(np.uint16) + uv_dn.astype(np.uint16)) >> 1).astype(np.uint8)
            mask2 = np.repeat(bad_chroma, 2, axis=1)
            uv_plane = np.where(mask2, uv_interp, uv_plane)

        nv12 = np.vstack((y_plane, uv_plane))
        return get_cv2().cvtColor(nv12, get_cv2().COLOR_YUV2RGB_NV12)

    def _capture_libcamera_nv12_frames(
        self,
        cam_path: str,
        width: int,
        height: int,
        min_warmup: int = 5,
        max_warmup: int = 16,
        keep: int = 1,
        first_frame_timeout: float = 4.5,
        total_timeout: float = 12.0,
    ) -> list[np.ndarray]:
        """Capture NV12 frames via isolated libcamerasrc subprocess with adaptive AGC convergence."""
        helper = """
import json, sys, time, gi
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo
Gst.init(None)
out_dir, cam_path = sys.argv[1], sys.argv[2]
w, h = int(sys.argv[3]), int(sys.argv[4])
min_wu, max_wu, keep = int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7])
first_to, total_to = float(sys.argv[8]), float(sys.argv[9])
pipe = Gst.parse_launch(
    f'libcamerasrc camera-name="{cam_path}" ! '
    f'video/x-raw,format=NV12,width={w},height={h} ! '
    f'appsink name=s max-buffers=1 drop=true sync=false'
)
appsink = pipe.get_by_name("s")
pipe.set_state(Gst.State.PLAYING)
t0 = time.monotonic()
deadline = t0 + total_to
got = 0
saved = 0
converged = False
prev_y = None
meta = {"stride_y": w, "stride_uv": w, "off_y": 0, "off_uv": w * h, "saved": 0}
while saved < keep:
    now = time.monotonic()
    if got == 0 and (now - t0) >= first_to:
        break
    if now >= deadline:
        break
    smp = appsink.emit("try-pull-sample", 200 * Gst.MSECOND)
    if smp is None:
        continue
    buf = smp.get_buffer()
    ok, mi = buf.map(Gst.MapFlags.READ)
    if not ok:
        continue
    try:
        if got == 0:
            vi = GstVideo.VideoInfo.new_from_caps(smp.get_caps())
            if vi:
                n_planes = int(vi.finfo.n_planes) if vi.finfo else 1
                meta["stride_y"] = int(vi.stride[0])
                meta["stride_uv"] = int(vi.stride[1]) if n_planes > 1 else int(vi.stride[0])
                meta["off_y"] = int(vi.offset[0])
                meta["off_uv"] = int(vi.offset[1]) if n_planes > 1 else int(vi.stride[0] * h)
        got += 1
        off_y = meta["off_y"]
        y_end = min(len(mi.data), off_y + h * meta["stride_y"])
        y_sample = mi.data[off_y:y_end:509]
        y_mean = (sum(y_sample) / len(y_sample)) if len(y_sample) > 0 else 0.0
        if not converged:
            is_bright_settled = (
                got >= min_wu and y_mean >= 24.0 and prev_y is not None and abs(y_mean - prev_y) < 3.5
            )
            if is_bright_settled or got >= max_wu:
                converged = True
            prev_y = y_mean
            if not converged:
                continue
        else:
            prev_y = y_mean
        with open(f"{out_dir}/f{saved}.nv12", "wb") as f:
            f.write(mi.data)
        saved += 1
        meta["saved"] = saved
    finally:
        buf.unmap(mi)
pipe.set_state(Gst.State.NULL)
pipe.get_state(1 * Gst.SECOND)
with open(f"{out_dir}/meta.json", "w") as f:
    json.dump(meta, f)
sys.exit(0 if saved > 0 else 2)
"""
        frames: list[np.ndarray] = []
        with tempfile.TemporaryDirectory(prefix="pinecam_raw_") as tmp_dir:
            cmd = [
                sys.executable,
                "-c",
                helper,
                tmp_dir,
                cam_path,
                str(width),
                str(height),
                str(min_warmup),
                str(max_warmup),
                str(keep),
                f"{first_frame_timeout:.2f}",
                f"{total_timeout:.2f}",
            ]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + total_timeout + 3.0
            try:
                while proc.poll() is None:
                    if self._closing.is_set() or time.monotonic() > deadline:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        return []
                    time.sleep(0.05)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=1.0)

            if proc.returncode != 0:
                return []
            meta_path = os.path.join(tmp_dir, "meta.json")
            if not os.path.exists(meta_path):
                return []
            with open(meta_path, "r") as mf:
                meta = json.load(mf)
            saved_n = int(meta.get("saved") or 0)
            for idx in range(saved_n):
                fpath = os.path.join(tmp_dir, f"f{idx}.nv12")
                if os.path.exists(fpath):
                    rgb = self._unpack_nv12_file(fpath, width, height, meta)
                    if rgb is not None:
                        frames.append(rgb)
        return frames

    def _capture_libcamera_rgba_frames(
        self,
        cam_path: str,
        width: int,
        height: int,
        min_warmup: int = 7,
        max_warmup: int = 14,
        keep: int = 2,
        first_frame_timeout: float = 5.0,
        total_timeout: float = 15.0,
        focus_subdev: Optional[str] = None,
        focus_pos: Optional[int] = None,
    ) -> list[np.ndarray]:
        """Capture native full-resolution BGR/RGBA frames via isolated libcamerasrc subprocess (SoftISP)."""
        w_min = max(160, width - 16)
        h_min = max(120, height - 8)
        helper = """
import fcntl, json, os, struct, sys, time, gi
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo
Gst.init(None)
out_dir, cam_path = sys.argv[1], sys.argv[2]
w_min, w_max, h_min, h_max = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6])
min_wu, max_wu, keep = int(sys.argv[7]), int(sys.argv[8]), int(sys.argv[9])
first_to, total_to = float(sys.argv[10]), float(sys.argv[11])
focus_subdev = sys.argv[12] if len(sys.argv) > 12 else ""
focus_pos = int(sys.argv[13]) if (len(sys.argv) > 13 and sys.argv[13] != "") else -1

def _reapply_vcm(dev, pos):
    if not dev or pos < 0 or not os.path.exists(dev):
        return
    VIDIOC_S_CTRL = 0xC008561C
    V4L2_CID_FOCUS_ABSOLUTE = 0x009A090A
    # Wiggle to a different value first so V4L2 never elides the write when ctrl->val == pos,
    # and approach from the low side to eliminate VCM mechanical hysteresis after power-on.
    wiggle = (pos - 24) if pos >= 24 else (pos + 24)
    try:
        fd = os.open(dev, os.O_RDWR)
        try:
            b1 = bytearray(struct.pack("Ii", V4L2_CID_FOCUS_ABSOLUTE, int(wiggle)))
            fcntl.ioctl(fd, VIDIOC_S_CTRL, b1)
            time.sleep(0.03)
            b2 = bytearray(struct.pack("Ii", V4L2_CID_FOCUS_ABSOLUTE, int(pos)))
            fcntl.ioctl(fd, VIDIOC_S_CTRL, b2)
        finally:
            os.close(fd)
    except OSError:
        pass

pipe = Gst.parse_launch(
    f'libcamerasrc camera-name="{cam_path}" ! '
    f'video/x-raw,format={{BGR,RGBA}},width=[{w_min},{w_max}],height=[{h_min},{h_max}] ! '
    f'appsink name=s max-buffers=1 drop=true sync=false'
)
appsink = pipe.get_by_name("s")
pipe.set_state(Gst.State.PLAYING)
t0 = time.monotonic()
deadline = t0 + total_to
got = 0
saved = 0
prev_luma = None
converged = False
vcm_applied_at_frame = -1
meta = {"width": w_max, "height": h_max, "stride": w_max * 3, "fmt": "BGR", "saved": 0}
while saved < keep:
    now = time.monotonic()
    if got == 0 and (now - t0) >= first_to:
        break
    if now >= deadline:
        break
    smp = appsink.emit("try-pull-sample", 200 * Gst.MSECOND)
    if smp is None:
        continue
    buf = smp.get_buffer()
    ok, mi = buf.map(Gst.MapFlags.READ)
    if not ok:
        continue
    try:
        if got == 0:
            vi = GstVideo.VideoInfo.new_from_caps(smp.get_caps())
            if vi:
                rw = int(vi.width)
                rh = int(vi.height)
                fmt = vi.finfo.name if vi.finfo else "BGR"
                bpp = 4 if fmt in ("RGBA", "RGBx", "BGRA", "BGRx") else 3
                meta["width"] = rw
                meta["height"] = rh
                meta["fmt"] = fmt
                vi_stride = int(vi.stride[0]) if vi.stride else rw * bpp
                buf_stride = (len(mi.data) // rh) if rh > 0 else rw * bpp
                meta["stride"] = buf_stride if (buf_stride >= rw * bpp and buf_stride < vi_stride) else vi_stride
        got += 1
        # Re-apply VCM focus once the sensor and VAF rail are fully awake & streaming
        if got == 1 and focus_subdev and focus_pos >= 0:
            _reapply_vcm(focus_subdev, focus_pos)
            vcm_applied_at_frame = got
        # Sample coarse luma across RGB bytes so SoftISP AE settles before saving
        sample = mi.data[0:len(mi.data):4093]
        luma = (sum(sample) / len(sample)) if sample else 0.0
        vcm_settled = (vcm_applied_at_frame < 0) or ((got - vcm_applied_at_frame) >= 4)
        if not converged:
            ae_settled = (
                got >= min_wu
                and 20.0 <= luma <= 185.0
                and prev_luma is not None
                and abs(luma - prev_luma) < 6.0
            )
            if (ae_settled and vcm_settled) or got >= max_wu:
                converged = True
            prev_luma = luma
            if not converged:
                continue
        else:
            prev_luma = luma
        with open(f"{out_dir}/f{saved}.raw", "wb") as f:
            f.write(mi.data)
        saved += 1
        meta["saved"] = saved
    finally:
        buf.unmap(mi)
pipe.set_state(Gst.State.NULL)
pipe.get_state(1 * Gst.SECOND)
with open(f"{out_dir}/meta.json", "w") as f:
    json.dump(meta, f)
sys.exit(0 if saved > 0 else 2)
"""
        frames: list[np.ndarray] = []
        with tempfile.TemporaryDirectory(prefix="pinecam_raw_") as tmp_dir:
            cmd = [
                sys.executable,
                "-c",
                helper,
                tmp_dir,
                cam_path,
                str(w_min),
                str(width),
                str(h_min),
                str(height),
                str(min_warmup),
                str(max_warmup),
                str(keep),
                f"{first_frame_timeout:.2f}",
                f"{total_timeout:.2f}",
                str(focus_subdev or ""),
                "" if focus_pos is None else str(int(focus_pos)),
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + total_timeout + 3.0
            try:
                while proc.poll() is None:
                    if self._closing.is_set() or time.monotonic() > deadline:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        return []
                    time.sleep(0.03)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=1.0)
            if proc.returncode != 0:
                self._reset_qcom_camss_media_links()
                return []
            meta_path = os.path.join(tmp_dir, "meta.json")
            if not os.path.exists(meta_path):
                self._reset_qcom_camss_media_links()
                return []
            with open(meta_path, "r", encoding="utf-8") as mf:
                meta = json.load(mf)
            rw = int(meta.get("width") or width)
            rh = int(meta.get("height") or height)
            fmt = str(meta.get("fmt") or "BGR")
            bpp = 4 if fmt in ("RGBA", "RGBx", "BGRA", "BGRx") else 3
            stride = int(meta.get("stride") or (rw * bpp))
            saved_n = int(meta.get("saved") or 0)
            for idx in range(saved_n):
                fpath = os.path.join(tmp_dir, f"f{idx}.raw")
                if not os.path.exists(fpath):
                    continue
                raw = np.fromfile(fpath, dtype=np.uint8)
                if raw.size < rh * stride:
                    continue
                rows = raw[: rh * stride].reshape((rh, stride))
                pix = rows[:, : rw * bpp].reshape((rh, rw, bpp))
                if fmt == "BGR":
                    frames.append(np.ascontiguousarray(pix[:, :, ::-1]))
                elif fmt in ("BGRA", "BGRx"):
                    frames.append(np.ascontiguousarray(pix[:, :, 2::-1]))
                else:
                    frames.append(np.ascontiguousarray(pix[:, :, :3]))
        self._reset_qcom_camss_media_links()
        return frames

    def _capture_highres_frame(
        self,
        cam: CameraInfo,
        flash_mode: str,
    ) -> Optional[tuple[bytes, int, int, float]]:
        """Temporarily run a one-shot full-resolution still pipeline and restore preview."""
        best_frame: Optional[tuple[bytes, int, int, float]] = None
        use_libcamera_direct = (
            self.resolution in ("2104x1560", "4208x3120") and bool(cam.camera_path)
        )
        use_imx371_fullsensor = self._uses_fullsensor_libcamera_preview(cam)
        if use_imx371_fullsensor:
            # Zero-freeze instant capture directly from the live 4648x3496 Quad-Bayer bridge
            live_bgr = self._grab_live_imx371_full_frame(timeout=1.5)
            if live_bgr is not None:
                w, h = map(int, self.resolution.split("x"))
                flip_method = self.get_effective_flip_method(cam)
                raw_rgb = self._decode_imx371_quad_bayer_still(live_bgr, is_bgr=True)
                del live_bgr
                if (w, h) != (raw_rgb.shape[1], raw_rgb.shape[0]):
                    sh, sw = raw_rgb.shape[:2]
                    target_ar = float(w) / float(h)
                    src_ar = float(sw) / float(sh)
                    if src_ar > target_ar + 0.02:
                        new_sw = max(2, int(round(sh * target_ar)) & ~1)
                        x0 = (sw - new_sw) // 2
                        raw_rgb = raw_rgb[:, x0 : x0 + new_sw]
                    elif target_ar > src_ar + 0.02:
                        new_sh = max(2, int(round(sw / target_ar)) & ~1)
                        y0 = (sh - new_sh) // 2
                        raw_rgb = raw_rgb[y0 : y0 + new_sh, :]
                    cv2 = get_cv2()
                    interp = cv2.INTER_AREA if (w < raw_rgb.shape[1] and h < raw_rgb.shape[0]) else cv2.INTER_CUBIC
                    raw_rgb = np.ascontiguousarray(cv2.resize(raw_rgb, (w, h), interpolation=interp))
                proc_rgb = self._apply_flip_crop_balance(
                    raw_rgb,
                    flip_method,
                    self.zoom,
                    0.0,
                    self.contrast,
                    self.saturation,
                )
                del raw_rgb
                oh, ow = proc_rgb.shape[:2]
                self.last_capture_note = f"{ow}×{oh} native"
                return (proc_rgb.tobytes(), ow, oh, time.monotonic())

        use_qcom_libcamera_rgba = use_imx371_fullsensor or (
            self._is_qcom_softisp_sensor(cam)
            and self.resolution in ("2320x1744", "2584x1940", "3840x2160", "4648x3496")
            and bool(cam.camera_path)
        )
        with self._lock:
            if self._closing.is_set():
                return None
            saved_focus_pos: Optional[int] = None
            saved_focus_subdev: Optional[str] = None
            if cam.has_focus and self.focus.available and self.focus.subdev:
                saved_focus_subdev = self.focus.subdev
                saved_focus_pos = self.focus.get_focus()
            self._stop_locked()
            time.sleep(0.22 if self._is_qcom_softisp_sensor(cam) else 0.16)
            w, h = map(int, self.resolution.split("x"))
            flip_method = self.get_effective_flip_method(cam)
            low_batt = self.battery.is_low_power_battery()
            color_workers = self.battery.recommended_worker_threads()

            strobe_used = False

            def _release_strobe() -> None:
                nonlocal strobe_used
                if strobe_used and flash_mode != "torch":
                    self.flash.strobe_off()
                    strobe_used = False

            try:
                if flash_mode == "on" and cam.has_flash and self.flash.available:
                    self.flash.strobe_on()
                    strobe_used = True

                if use_qcom_libcamera_rgba:
                    cap_w, cap_h = (4648, 3496) if use_imx371_fullsensor else (w, h)
                    keep_n = 2 if (cap_w >= 3840 and not use_imx371_fullsensor) else 1
                    frames = self._capture_libcamera_rgba_frames(
                        cam.camera_path,
                        cap_w,
                        cap_h,
                        min_warmup=7,
                        max_warmup=14,
                        keep=keep_n,
                        first_frame_timeout=5.0,
                        total_timeout=15.0,
                        focus_subdev=saved_focus_subdev,
                        focus_pos=saved_focus_pos,
                    )
                    _release_strobe()
                    if frames:
                        if len(frames) > 1:
                            # Pick the sharpest frame (subsampled center crop) to reject handshake blur at 10fps
                            def _center_sharpness(arr: np.ndarray) -> float:
                                fh, fw = arr.shape[:2]
                                y0, y1 = fh // 4, (3 * fh) // 4
                                x0, x1 = fw // 4, (3 * fw) // 4
                                patch = arr[y0:y1:4, x0:x1:4]
                                return self._compute_focus_score(patch)

                            raw_rgb = max(frames, key=_center_sharpness)
                        else:
                            raw_rgb = frames[-1]
                        del frames
                        if use_imx371_fullsensor:
                            raw_rgb = self._decode_imx371_quad_bayer_still(raw_rgb)
                        if use_imx371_fullsensor and (w, h) != (raw_rgb.shape[1], raw_rgb.shape[0]):
                            # Aspect-preserving center crop (for 16:9 targets) then high-quality resize
                            sh, sw = raw_rgb.shape[:2]
                            target_ar = float(w) / float(h)
                            src_ar = float(sw) / float(sh)
                            if src_ar > target_ar + 0.02:
                                new_sw = max(2, int(round(sh * target_ar)) & ~1)
                                x0 = (sw - new_sw) // 2
                                raw_rgb = raw_rgb[:, x0 : x0 + new_sw]
                            elif target_ar > src_ar + 0.02:
                                new_sh = max(2, int(round(sw / target_ar)) & ~1)
                                y0 = (sh - new_sh) // 2
                                raw_rgb = raw_rgb[y0 : y0 + new_sh, :]
                            cv2 = get_cv2()
                            interp = cv2.INTER_AREA if (w < raw_rgb.shape[1] and h < raw_rgb.shape[0]) else cv2.INTER_CUBIC
                            raw_rgb = np.ascontiguousarray(
                                cv2.resize(raw_rgb, (w, h), interpolation=interp)
                            )
                        proc_rgb = self._apply_flip_crop_balance(
                            raw_rgb,
                            flip_method,
                            self.zoom,
                            0.0,
                            self.contrast,
                            self.saturation,
                        )
                        del raw_rgb
                        oh, ow = proc_rgb.shape[:2]
                        self.last_capture_note = f"{ow}×{oh} native"
                        best_frame = (proc_rgb.tobytes(), ow, oh, time.monotonic())
                        del proc_rgb
                elif use_libcamera_direct:
                    raw_rgb: Optional[np.ndarray] = None
                    is_rear_imx258 = bool(
            cam
            and cam.facing == "rear"
            and (not cam.sensor or "imx258" in cam.sensor.lower() or cam.sensor.lower() == "rear")
        )
                    if self.resolution == "2104x1560":
                        frames = self._capture_libcamera_nv12_frames(
                            cam.camera_path,
                            2104,
                            1560,
                            min_warmup=5,
                            max_warmup=16,
                            keep=1,
                            first_frame_timeout=4.5,
                            total_timeout=10.0,
                        )
                        _release_strobe()
                        if frames:
                            raw_rgb = frames[-1]
                            self.last_capture_note = "2104×1560 native"
                        del frames
                    else:
                        if not self._native_4208_blocked:
                            frames_full = self._capture_libcamera_nv12_frames(
                                cam.camera_path,
                                4208,
                                3120,
                                min_warmup=4,
                                max_warmup=10,
                                keep=1,
                                first_frame_timeout=3.5,
                                total_timeout=10.0,
                            )
                            if frames_full:
                                _release_strobe()
                                raw_rgb = frames_full[-1]
                                self.last_capture_note = "4208×3120 native 13MP"
                            del frames_full
                            if raw_rgb is None:
                                self._native_4208_blocked = True

                        if raw_rgb is None and not self._closing.is_set():
                            burst_keep = 1 if low_batt else 2
                            burst = self._capture_libcamera_nv12_frames(
                                cam.camera_path,
                                2104,
                                1560,
                                min_warmup=5,
                                max_warmup=15,
                                keep=burst_keep,
                                first_frame_timeout=4.5,
                                total_timeout=10.0,
                            )
                            _release_strobe()
                            if burst:
                                # Merge, flip/crop, color-calibrate, and sharpen at 2104x1560 (4x faster), then 2x cubic upscale
                                merged_base = self._merge_frames_to_full_res(
                                    burst, 4208, 3120, upscale=False
                                )
                                del burst
                                proc_base = self._apply_flip_crop_balance(
                                    merged_base,
                                    flip_method,
                                    self.zoom,
                                    0.0,
                                    self.contrast,
                                    self.saturation,
                                )
                                del merged_base
                                proc_base = apply_color_pipeline(
                                    proc_base,
                                    wb_mode=self.wb_mode,
                                    exposure_ev=self.exposure_ev,
                                    color_calib=self.color_calibration,
                                    is_rear_imx258=is_rear_imx258,
                                    sensor=cam.sensor or cam.facing,
                                    document_mode=(self.focus_mode == "documents"),
                                    max_workers=color_workers,
                                )
                                cv2 = get_cv2()
                                blur = cv2.GaussianBlur(proc_base, (0, 0), 0.9)
                                proc_base = cv2.addWeighted(proc_base, 1.25, blur, -0.25, 0)
                                del blur
                                bh, bw = proc_base.shape[:2]
                                upscaled = np.ascontiguousarray(
                                    cv2.resize(proc_base, (bw * 2, bh * 2), interpolation=cv2.INTER_CUBIC)
                                )
                                del proc_base
                                self._last_frame_color_applied = True
                                self.last_capture_note = (
                                    "4208×3120 (13MP Eco)" if burst_keep == 1 else "4208×3120 (13MP MFSR)"
                                )
                                best_frame = (upscaled.tobytes(), bw * 2, bh * 2, time.monotonic())
                                del upscaled
                            else:
                                del burst
                        else:
                            _release_strobe()

                    if raw_rgb is not None and best_frame is None:
                        proc_rgb = self._apply_flip_crop_balance(
                            raw_rgb,
                            flip_method,
                            self.zoom,
                            0.0,
                            self.contrast,
                            self.saturation,
                        )
                        del raw_rgb
                        oh, ow = proc_rgb.shape[:2]
                        best_frame = (proc_rgb.tobytes(), ow, oh, time.monotonic())
                        del proc_rgb
                else:
                    out_w, out_h = self._oriented_dimensions(cam, w, h)
                    top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)

                    still_caps = self._src_caps_for(cam, w, h)
                    still_pipe_desc = (
                        f'pipewiresrc target-object="{cam.node_name}" do-timestamp=true ! '
                        f'{still_caps} ! '
                        f'videoconvert ! '
                        f'videobalance brightness=0.0 contrast={self.contrast:.3f} saturation={self.saturation:.3f} hue=0.0 ! '
                        f'videoflip method={flip_method} ! '
                        f'videocrop top={top} bottom={bottom} left={left} right={right} ! '
                        f'videoconvert ! video/x-raw,format=RGB ! '
                        f'appsink name=s max-buffers=1 drop=true sync=false'
                    )

                    for attempt in range(2):
                        still_pipe: Optional[Gst.Pipeline] = None
                        try:
                            still_pipe = Gst.parse_launch(still_pipe_desc)
                            appsink = still_pipe.get_by_name("s")
                            bus = still_pipe.get_bus()
                            still_pipe.set_state(Gst.State.PLAYING)
                            if self.on_stream_active:
                                threading.Thread(target=self.on_stream_active, args=(cam,), daemon=True).start()

                            # Allow RkISP1 AWB/AGC ~10 frames to converge so high-res stills avoid green cast
                            target_frames = 10
                            got = 0
                            deadline = time.monotonic() + 6.5
                            smp = None
                            msg = None
                            while got < target_frames and time.monotonic() < deadline:
                                if self._closing.is_set():
                                    break
                                msg = bus.timed_pop_filtered(20 * Gst.MSECOND, Gst.MessageType.ERROR)
                                if msg is not None:
                                    msg = None
                                    break
                                smp = appsink.emit("try-pull-sample", 300 * Gst.MSECOND)
                                if smp is not None:
                                    extracted = self._extract_rgb_from_sample(smp)
                                    smp = None
                                    if extracted is not None:
                                        best_frame = extracted
                                        got += 1
                        finally:
                            smp = None
                            msg = None
                            if still_pipe is not None:
                                still_pipe.set_state(Gst.State.NULL)
                                still_pipe.get_state(1 * Gst.SECOND)
                            appsink = None
                            bus = None
                            still_pipe = None
                            gc.collect()

                        if best_frame is not None or self._closing.is_set():
                            break
                        if attempt == 0:
                            time.sleep(0.45)
                    _release_strobe()
                    if best_frame is not None:
                        self.last_capture_note = f"{w}×{h}"
            finally:
                _release_strobe()
                time.sleep(0.25 if self._is_qcom_softisp_sensor(cam) else 0.16)
                gc.collect()

        # Restore live preview asynchronously so viewfinder resumes in parallel with JPEG encoding
        self._restore_preview_on_main(cam, wait=False)
        if saved_focus_pos is not None and cam.has_focus and self.focus.available:
            def _reapply_preview_focus(pos: int) -> None:
                time.sleep(0.45)
                if self._closing.is_set() or self.camera != cam:
                    return
                wiggle = (pos - 24) if pos >= 24 else (pos + 24)
                self.focus.set_focus(wiggle)
                time.sleep(0.03)
                self.focus.set_focus(pos)

            threading.Thread(target=_reapply_preview_focus, args=(saved_focus_pos,), daemon=True).start()
        return best_frame

    def capture_photo(
        self,
        output_dir: str = PICTURES_DIR,
        flash_mode: str = "off",
        mirror_saved_front: bool = False,
        gps_fix: Optional[GPSFix] = None,
    ) -> str:
        """Capture at the selected still resolution and save as a JPEG with EXIF metadata."""
        os.makedirs(output_dir, exist_ok=True)
        cam = self.camera
        strobe_used = False
        self.last_capture_note = ""
        self._last_frame_color_applied = False

        used_preview_frame = not (cam and self.resolution != self.preview_resolution)
        if not used_preview_frame:
            frame = self._capture_highres_frame(cam, flash_mode)
        else:
            try:
                if flash_mode == "on" and cam and cam.has_flash and self.flash.available:
                    self.flash.strobe_on()
                    strobe_used = True
                    time.sleep(0.28)
                    frame = self.get_latest_frame(min_timestamp=time.monotonic() - 0.02, timeout=2.0)
                else:
                    frame = self.get_latest_frame(min_timestamp=0.0, timeout=2.5)
            finally:
                if strobe_used and flash_mode != "torch":
                    self.flash.strobe_off()
            if frame:
                self.last_capture_note = f"{frame[1]}×{frame[2]}"

        if not frame:
            raise RuntimeError("No camera frame available to capture")

        rgb_bytes, w, h, _ = frame
        frame = None
        rgb_arr = np.frombuffer(rgb_bytes, dtype=np.uint8, count=w * h * 3).reshape((h, w, 3))
        is_rear_imx258 = bool(
            cam
            and cam.facing == "rear"
            and (not cam.sensor or "imx258" in cam.sensor.lower() or cam.sensor.lower() == "rear")
        )
        sensor_id = (cam.sensor or cam.facing) if cam else "rear"
        if self._last_frame_color_applied:
            proc_arr = rgb_arr
        else:
            proc_arr = apply_color_pipeline(
                rgb_arr,
                wb_mode=self.wb_mode,
                exposure_ev=0.0 if used_preview_frame else self.exposure_ev,
                color_calib=self.color_calibration,
                is_rear_imx258=is_rear_imx258,
                sensor=sensor_id,
                document_mode=(self.focus_mode == "documents"),
                max_workers=self.battery.recommended_worker_threads(),
            )
        img = Image.fromarray(proc_arr, mode="RGB")
        del proc_arr, rgb_arr, rgb_bytes

        # Apply the same stream image-orientation tag rotation gtk4paintablesink displays on live preview
        # (Direct libcamerasrc preview pipelines already bake the sensor orientation flip into the preview.)
        if used_preview_frame and (
            self._uses_fullsensor_libcamera_preview(cam) or self._fullfov_libcamera_mode(cam) is not None
        ):
            display_orient = "rotate-0"
        else:
            display_orient = self.get_display_image_orientation(cam)
        oriented_img = self.apply_image_orientation_pil(img, display_orient)
        if oriented_img is not img:
            img.close()
            img = oriented_img

        if used_preview_frame:
            self.last_capture_note = f"{img.width}×{img.height}"

        # If front preview is mirrored, un-mirror left/right on the upright photo unless mirrored selfies requested
        if cam and cam.facing == "front" and self.mirror_preview and not mirror_saved_front:
            mirrored_img = ImageOps.mirror(img)
            img.close()
            img = mirrored_img

        now = datetime.now()
        cam_tag = self.camera_filename_tag(cam)
        base = f'{now.strftime("IMG_%Y%m%d_%H%M%S")}_{cam_tag}'
        out_path = os.path.join(output_dir, f"{base}.jpg")
        idx = 1
        while os.path.exists(out_path):
            out_path = os.path.join(output_dir, f"{base}_{idx}.jpg")
            idx += 1

        exif = img.getexif()
        exif[271] = "PINE64"
        exif[272] = "PinePhone Pro"
        exif[274] = 1
        exif[305] = "PineCamera"
        exif[306] = now.strftime("%Y:%m:%d %H:%M:%S")
        if cam and self.last_capture_note:
            tags = [f"{cam.sensor} {self.last_capture_note.replace('×', 'x')}"]
            if self.wb_mode != "auto":
                tags.append(f"WB:{get_wb_label(self.wb_mode)}")
            if abs(self.exposure_ev) > 1e-2:
                tags.append(f"EV:{self.exposure_ev:+.2f}")
            if self.color_calibration:
                tags.append("Calib")
            if self.focus_mode != "auto":
                tags.append(self.focus_mode.title())
            exif[270] = " ".join(tags)
        if gps_fix is not None:
            exif[0x8825] = self.build_gps_ifd(gps_fix)

        jpeg_q = 94 if self.resolution == "4208x3120" else 92
        is_large_still = (img.width * img.height) >= 8_000_000
        try:
            img.save(out_path, format="JPEG", quality=jpeg_q, exif=exif.tobytes())
        finally:
            img.close()
            del img
            if is_large_still:
                gc.collect()

        exiftool = shutil.which("exiftool")
        if exiftool and cam:
            dt_str = now.strftime("%Y:%m:%d %H:%M:%S")
            lens_str = f"{cam.sensor} ({cam.facing})"
            threading.Thread(
                target=lambda: subprocess.run(
                    [
                        exiftool,
                        "-overwrite_original",
                        "-q",
                        f"-DateTimeOriginal={dt_str}",
                        f"-CreateDate={dt_str}",
                        f"-LensModel={lens_str}",
                        out_path,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                ),
                daemon=True,
            ).start()

        return out_path

    @staticmethod
    def _compute_focus_score(patch: np.ndarray) -> float:
        """Noise-robust, brightness-normalized sharpness metric (Tenengrad + Laplacian)."""
        if patch.size == 0:
            return 0.0
        cv2 = get_cv2()
        if patch.shape[0] > 220 or patch.shape[1] > 220:
            patch = patch[::2, ::2]
        gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY) if patch.ndim == 3 else patch
        blur = cv2.GaussianBlur(gray, (3, 3), 0)
        gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
        tenengrad = float(np.mean(gx * gx + gy * gy))
        lap = float(cv2.Laplacian(blur, cv2.CV_32F).var())
        luma_norm = (float(np.mean(blur)) + 16.0) ** 2
        return (tenengrad + 4.0 * lap) / luma_norm

    def autofocus_sweep(
        self,
        roi_norm: tuple[float, float] = (0.5, 0.5),
        mode: Optional[str] = None,
    ) -> Optional[tuple[int, float]]:
        """Run fast coarse + golden-section contrast AF sweep with VCM-aware settle."""
        if not self.focus.available or self._af_running:
            return None
        preset_key = mode if (mode in FOCUS_MODE_PRESETS) else self.focus_mode
        preset = FOCUS_MODE_PRESETS.get(preset_key, FOCUS_MODE_PRESETS["auto"])
        # Scale presets proportionally for VCM lenses with a different range than dw9714 (0..1023),
        # such as OnePlus 6's lc898217xc (0..2047).
        span_scale = max(1.0, float(self.focus.max_val - self.focus.min_val) / 1023.0)
        min_pos = max(self.focus.min_val, int(round(int(preset["min_pos"]) * span_scale)))
        max_pos = min(self.focus.max_val, int(round(int(preset["max_pos"]) * span_scale)))
        micro_step = max(1, int(round(int(preset["micro_step"]) * span_scale)))
        roi_frac = float(preset["roi_frac"])
        fast_vcm = self._is_qcom_softisp_sensor(self.camera)
        # QCOM SoftISP + GStreamer queue latency is ~190-215ms (~6 frames at 30fps);
        # waiting 0.22s + 1 fresh frame guarantees we never score the previous VCM position.
        settle_s = 0.22 if fast_vcm else 0.14
        frame_wait_delta = 1 if fast_vcm else 2

        self._af_running = True
        cache: dict[int, float] = {}
        try:
            def eval_frame(frame_tuple: tuple[bytes, int, int, float]) -> float:
                rgb, w, h, _ = frame_tuple
                arr = np.frombuffer(rgb, dtype=np.uint8, count=w * h * 3).reshape((h, w, 3))
                cx = int(max(0.12, min(0.88, roi_norm[0])) * w)
                cy = int(max(0.12, min(0.88, roi_norm[1])) * h)
                rw = max(64, int(w * roi_frac))
                rh = max(64, int(h * roi_frac))
                x0 = max(0, cx - rw // 2)
                y0 = max(0, cy - rh // 2)
                patch = arr[y0 : min(h, y0 + rh), x0 : min(w, x0 + rw)]
                return self._compute_focus_score(patch)

            def wait_for_seq(target_seq: int, wait_s: float = 0.50) -> None:
                deadline = time.monotonic() + wait_s
                while self._frame_seq < target_seq and time.monotonic() < deadline:
                    if self._closing.is_set():
                        return
                    time.sleep(0.012)

            def score_at(pos: int, avg_frames: int = 1) -> float:
                pos_c = max(min_pos, min(max_pos, int(pos)))
                if pos_c in cache:
                    return cache[pos_c]
                seq0 = self._frame_seq
                self.focus.set_focus(pos_c)
                time.sleep(settle_s)
                wait_for_seq(seq0 + frame_wait_delta, wait_s=0.35)
                if self._closing.is_set():
                    return 0.0
                frame = self.get_latest_frame(min_timestamp=time.monotonic() - 0.08, timeout=0.30)
                if not frame:
                    return 0.0
                scores = [eval_frame(frame)]
                for _ in range(max(0, avg_frames - 1)):
                    next_seq = self._frame_seq + 1
                    wait_for_seq(next_seq, wait_s=0.25)
                    f2 = self.get_latest_frame_now()
                    if f2:
                        scores.append(eval_frame(f2))
                sc = float(np.mean(scores))
                cache[pos_c] = sc
                return sc

            # Stage 1: 6-point global coarse scan across [min_pos, max_pos]
            span = max(1, max_pos - min_pos)
            coarse_n = 6
            coarse_positions = [int(round(min_pos + span * i / (coarse_n - 1))) for i in range(coarse_n)]
            coarse_step = max(1, span // (coarse_n - 1))

            best_pos = max(min_pos, min(max_pos, self.focus.get_focus() or int(preset["init_pos"])))
            best_score = -1.0
            for pos in coarse_positions:
                if self._closing.is_set():
                    return None
                sc = score_at(pos, avg_frames=1)
                if sc > best_score:
                    best_score = sc
                    best_pos = pos

            # Stage 2: Golden-section peak refinement within [best_pos - coarse_step, best_pos + coarse_step]
            lo = max(min_pos, best_pos - coarse_step)
            hi = min(max_pos, best_pos + coarse_step)
            tol = max(14, micro_step * 2)
            inv_phi = 0.61803398875
            x1 = int(round(hi - (hi - lo) * inv_phi))
            x2 = int(round(lo + (hi - lo) * inv_phi))
            s1 = score_at(x1, avg_frames=1)
            s2 = score_at(x2, avg_frames=1)
            for p_cand, s_cand in ((x1, s1), (x2, s2)):
                if s_cand > best_score:
                    best_score = s_cand
                    best_pos = p_cand
            for _ in range(5):
                if self._closing.is_set() or (hi - lo) <= tol:
                    break
                if s1 < s2:
                    lo = x1
                    x1, s1 = x2, s2
                    x2 = int(round(lo + (hi - lo) * inv_phi))
                    s2 = score_at(x2, avg_frames=1)
                    if s2 > best_score:
                        best_score = s2
                        best_pos = x2
                else:
                    hi = x2
                    x2, s2 = x1, s1
                    x1 = int(round(hi - (hi - lo) * inv_phi))
                    s1 = score_at(x1, avg_frames=1)
                    if s1 > best_score:
                        best_score = s1
                        best_pos = x1

            # Approach final focus from the low side to eliminate VCM mechanical hysteresis
            approach = max(min_pos, best_pos - 24)
            if approach < best_pos:
                self.focus.set_focus(approach)
                time.sleep(0.05)
            self.focus.set_focus(best_pos)
            return best_pos, best_score
        finally:
            self._af_running = False

    def start_recording(self, output_dir: str = VIDEOS_DIR, with_audio: bool = True) -> str:
        """Switch pipeline into live viewfinder + MP4 H.264/AAC recording."""
        with self._lock:
            if not self.camera:
                raise RuntimeError("No active camera")
            os.makedirs(output_dir, exist_ok=True)

            now = datetime.now()
            cam_tag = self.camera_filename_tag(self.camera)
            base = f'{now.strftime("VID_%Y%m%d_%H%M%S")}_{cam_tag}'
            out_path = os.path.join(output_dir, f"{base}.mp4")
            idx = 1
            while os.path.exists(out_path):
                out_path = os.path.join(output_dir, f"{base}_{idx}.mp4")
                idx += 1

            cam = self.camera
            # Use 1920x1080 if selected for 16:9 HD video, else use smooth preview resolution
            rec_res = self.resolution if self.resolution == "1920x1080" else self.preview_resolution
            w, h = map(int, rec_res.split("x"))

            flip_method = self.get_effective_flip_method(cam)
            out_w, out_h = self._oriented_dimensions(cam, w, h)
            top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)

            self._stop_locked()

            audio_branch = ""
            if with_audio:
                audio_branch = (
                    "pulsesrc do-timestamp=true ! "
                    "audioconvert ! audioresample ! "
                    "avenc_aac bitrate=128000 ! aacparse ! queue ! mux. "
                )

            fullfov_mode = self._fullfov_libcamera_mode(cam)
            if self._uses_fullsensor_libcamera_preview(cam):
                rec_w, rec_h = 1160, 872
                flip_method = self.get_effective_flip_method(cam)
                out_w, out_h = self._oriented_dimensions(cam, rec_w, rec_h)
                top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)
                orient_flip = self._sensor_orientation_videoflip(cam)
                orient_stage = f"videoflip method={orient_flip} ! " if orient_flip != "none" else ""
                src_stage = (
                    f'appsrc name=qbsrc is-live=true format=time do-timestamp=true block=false max-bytes=9000000 '
                    f'caps="video/x-raw,format=RGB,width={rec_w},height={rec_h},framerate=10/1" ! '
                )
                qb_cam_path: Optional[str] = cam.camera_path
                self._used_direct_libcamera = True
            elif fullfov_mode is not None:
                qb_cam_path = None
                src_w, src_h = fullfov_mode
                orient_flip = self._sensor_orientation_videoflip(cam)
                orient_stage = f"videoflip method={orient_flip} ! " if orient_flip != "none" else ""
                aspect_crop_stage = ""
                if (w / h) > 1.55:
                    crop_h = max(120, int(round(src_w * h / w)) & ~1)
                    tb_ar = max(0, (src_h - crop_h) // 2) & ~1
                    if tb_ar > 0:
                        aspect_crop_stage = f"videocrop top={tb_ar} bottom={tb_ar} ! "
                src_stage = (
                    f'libcamerasrc camera-name="{cam.camera_path}" name=src ! '
                    f'video/x-raw,format=RGBA,width=[{src_w - 16},{src_w}],height=[{src_h - 8},{src_h}] ! '
                    f'{aspect_crop_stage}'
                    f'videoscale method=0 ! video/x-raw,format=RGBA,width={w},height={h} ! '
                )
                self._used_direct_libcamera = True
            else:
                qb_cam_path = None
                self._used_direct_libcamera = False
                rec_src_caps = self._src_caps_for(cam, w, h)
                orient_stage = ""
                src_stage = (
                    f'pipewiresrc target-object="{cam.node_name}" do-timestamp=true name=src ! '
                    f'{rec_src_caps} ! '
                )
            pipe_desc = (
                f'{src_stage}'
                f'videoconvert ! '
                f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} hue={self.hue:.3f} ! '
                f'videoflip name=flip method={flip_method} ! '
                f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
                f'{orient_stage}'
                f'tee name=t '
                f't. ! queue leaky=downstream max-size-buffers=2 ! videoconvert ! gtk4paintablesink name=sink sync=false qos=false '
                f't. ! queue max-size-buffers=30 leaky=downstream ! videorate ! video/x-raw,framerate=24/1 ! '
                f'videoconvert ! video/x-raw,format=I420 ! '
                f'x264enc tune=zerolatency speed-preset=ultrafast bitrate=4000 key-int-max=24 ! '
                f'video/x-h264,profile=baseline ! h264parse ! queue ! mux. '
                f'{audio_branch}'
                f'mp4mux name=mux faststart=true ! filesink location="{out_path}"'
            )

            self.recording_path = out_path
            self.is_recording = True
            self._frame_seq = 0
            self._last_frame_monotonic = time.monotonic()
            self._launch_pipeline(pipe_desc, qb_camera_path=qb_cam_path)
            return out_path

    def stop_recording(self) -> Optional[str]:
        """Finalize the MP4 via EOS and restore live preview pipeline."""
        cam_to_restore: Optional[CameraInfo] = None
        with self._lock:
            out_path = self.recording_path
            if self._pipeline and self.is_recording:
                bus = self._pipeline.get_bus()
                if bus and self._bus_watch_id is not None:
                    try:
                        bus.disconnect(self._bus_watch_id)
                    except Exception:
                        pass
                    self._bus_watch_id = None
                    try:
                        bus.remove_signal_watch()
                    except Exception:
                        pass

                self._pipeline.send_event(Gst.Event.new_eos())
                if bus:
                    bus.timed_pop_filtered(
                        5 * Gst.SECOND,
                        Gst.MessageType.EOS | Gst.MessageType.ERROR,
                    )

            self.is_recording = False
            self.recording_path = None
            self._stop_locked()
            cam_to_restore = self.camera

        if cam_to_restore:
            self._restore_preview_on_main(cam_to_restore)
        return out_path

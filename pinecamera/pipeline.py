"""GStreamer camera pipeline: zero-freeze viewfinder, on-demand photo, AF sweep, and MP4 recording."""

from __future__ import annotations

import gc
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import cv2
import gi
import numpy as np
from PIL import Image, ImageOps
from PIL.TiffImagePlugin import IFDRational

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import GLib, Gst, GstVideo

from .gps import GPSFix
from .hardware import CameraInfo, FlashController, FocusController

Gst.init(None)

PICTURES_DIR = "/home/mobian/Pictures/Camera"
VIDEOS_DIR = "/home/mobian/Videos/Camera"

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
    ) -> None:
        self.flash = flash
        self.focus = focus
        self.on_paintable = on_paintable
        self.on_error = on_error
        self.on_stream_active = on_stream_active

        self._lock = threading.RLock()
        self._op_lock = threading.Lock()
        self._op_gen: int = 0
        self._closing = threading.Event()
        self._pipeline: Optional[Gst.Pipeline] = None
        self._bus_watch_id: Optional[int] = None
        self._crop_elem: Optional[Gst.Element] = None
        self._bal_elem: Optional[Gst.Element] = None
        self._sink_elem: Optional[Gst.Element] = None

        self.camera: Optional[CameraInfo] = None
        self.resolution: str = "1280x720"         # Selected still capture resolution
        self.preview_resolution: str = "1280x720" # Smooth live viewfinder resolution
        self.rotation_override: str = "auto"
        self.device_orientation: str = "normal"
        self.mirror_preview: bool = True
        self.zoom: float = 1.0
        self.brightness: float = 0.0  # -0.4 to +0.4
        self.contrast: float = 1.0    # 0.5 to 1.5
        self.saturation: float = 1.0  # 0.0 to 2.0

        self.is_recording: bool = False
        self.recording_path: Optional[str] = None
        self._af_running: bool = False

        self._frame_seq: int = 0
        self._last_frame_monotonic: float = 0.0
        self._preview_started_at: float = 0.0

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
    def preview_resolution_for(_still_res: str) -> str:
        """Keep the live viewfinder on the fast, stable 1280x720 PipeWire stream."""
        return "1280x720"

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

            self.preview_resolution = self.preview_resolution_for(self.resolution)
            w, h = map(int, self.preview_resolution.split("x"))
            flip_method = self.get_effective_flip_method(camera)
            out_w, out_h = self._oriented_dimensions(camera, w, h)
            top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)

            pipe_desc = (
                f'pipewiresrc target-object="{camera.node_name}" do-timestamp=true name=src ! '
                f'video/x-raw,width={w},height={h} ! '
                f'videoconvert ! '
                f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} ! '
                f'videoflip name=flip method={flip_method} ! '
                f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
                f'videoconvert ! '
                f'gtk4paintablesink name=sink sync=false qos=false enable-last-sample=true'
            )

            self._frame_seq = 0
            self._last_frame_monotonic = time.monotonic()
            self._preview_started_at = self._last_frame_monotonic
            self._launch_pipeline(pipe_desc)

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
            time.sleep(0.05)
            with self._lock:
                with self._op_lock:
                    if my_gen != self._op_gen:
                        return
                was_running = self._pipeline is not None
                self._stop_locked()
                if was_running:
                    time.sleep(0.40)
            GLib.idle_add(_finish_on_main)

        threading.Thread(target=_worker, daemon=True).start()

    def set_still_resolution_async(
        self,
        camera: CameraInfo,
        resolution: str,
        on_done: Optional[Callable[[Optional[Exception]], None]] = None,
    ) -> None:
        """Update still capture resolution without tearing down the live viewfinder."""
        if resolution in camera.supported_resolutions:
            self.resolution = resolution
        else:
            self.resolution = camera.default_resolution

        if self._pipeline is None or self.camera != camera:
            self.start_preview_async(camera, resolution=self.resolution, on_done=on_done)
            return

        if on_done:
            on_done(None)

    def _launch_pipeline(self, pipe_desc: str, async_play: bool = True) -> None:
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
                        started_cam = self.camera
                if started_cam is not None and self.on_stream_active:
                    self.on_stream_active(started_cam)

            threading.Thread(target=_play, daemon=True).start()
        else:
            pipe.set_state(Gst.State.PLAYING)
            if self.camera is not None and self.on_stream_active:
                self.on_stream_active(self.camera)

    def _on_bus_message(self, _bus: Gst.Bus, msg: Gst.Message, owner_pipe: Gst.Pipeline, launched_gen: int) -> None:
        if self._pipeline is not owner_pipe or self._op_gen != launched_gen:
            return
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            if self.on_error:
                self.on_error(f"{err.message} ({dbg})" if dbg else err.message)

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

    def _stop_locked(self) -> None:
        """Stop active pipeline assuming self._lock is held."""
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
    ) -> None:
        """Update live brightness/contrast/saturation via videobalance."""
        if brightness is not None:
            self.brightness = max(-0.5, min(0.5, float(brightness)))
        if contrast is not None:
            self.contrast = max(0.3, min(2.0, float(contrast)))
        if saturation is not None:
            self.saturation = max(0.0, min(2.0, float(saturation)))
        if self._bal_elem:
            self._bal_elem.set_property("brightness", self.brightness)
            self._bal_elem.set_property("contrast", self.contrast)
            self._bal_elem.set_property("saturation", self.saturation)

    def get_latest_frame_now(self) -> Optional[tuple[bytes, int, int, float]]:
        """Non-blocking snapshot of the sink's current last-sample as RGB."""
        sink = self._sink_elem
        if not sink:
            return None
        sample = sink.get_property("last-sample")
        return self._extract_rgb_from_sample(sample) if sample else None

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

    def _restore_preview_on_main(self, cam: CameraInfo) -> None:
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
        while not restored.wait(timeout=0.1):
            if self._closing.is_set():
                return

    def _capture_highres_frame(
        self,
        cam: CameraInfo,
        flash_mode: str,
    ) -> Optional[tuple[bytes, int, int, float]]:
        """Temporarily run a one-shot full-resolution still pipeline and restore preview."""
        best_frame: Optional[tuple[bytes, int, int, float]] = None
        with self._lock:
            if self._closing.is_set():
                return None
            self._stop_locked()
            time.sleep(0.35)
            w, h = map(int, self.resolution.split("x"))
            flip_method = self.get_effective_flip_method(cam)
            out_w, out_h = self._oriented_dimensions(cam, w, h)
            top, bottom, left, right = self._compute_crop_margins(out_w, out_h, self.zoom)

            still_pipe_desc = (
                f'pipewiresrc target-object="{cam.node_name}" do-timestamp=true ! '
                f'video/x-raw,width={w},height={h} ! '
                f'videoconvert ! '
                f'videobalance brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} ! '
                f'videoflip method={flip_method} ! '
                f'videocrop top={top} bottom={bottom} left={left} right={right} ! '
                f'videoconvert ! video/x-raw,format=RGB ! '
                f'appsink name=s max-buffers=1 drop=true sync=false'
            )

            strobe_used = False
            try:
                if flash_mode == "on" and cam.has_flash and self.flash.available:
                    self.flash.strobe_on()
                    strobe_used = True

                for attempt in range(2):
                    still_pipe: Optional[Gst.Pipeline] = None
                    try:
                        still_pipe = Gst.parse_launch(still_pipe_desc)
                        appsink = still_pipe.get_by_name("s")
                        bus = still_pipe.get_bus()
                        still_pipe.set_state(Gst.State.PLAYING)
                        if self.on_stream_active:
                            threading.Thread(target=self.on_stream_active, args=(cam,), daemon=True).start()

                        target_frames = 2
                        got = 0
                        deadline = time.monotonic() + 4.5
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
            finally:
                if strobe_used and flash_mode != "torch":
                    self.flash.strobe_off()
                time.sleep(0.35)

        # Restore live preview outside self._lock so GTK main thread can acquire self._lock cleanly
        self._restore_preview_on_main(cam)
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

        if cam and self.resolution != self.preview_resolution:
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

        if not frame:
            raise RuntimeError("No camera frame available to capture")

        rgb_bytes, w, h, _ = frame
        img = Image.frombytes("RGB", (w, h), rgb_bytes)

        # If front preview is mirrored, un-mirror saved photo unless user explicitly wants mirrored selfies
        if cam and cam.facing == "front" and self.mirror_preview and not mirror_saved_front:
            img = ImageOps.mirror(img)

        now = datetime.now()
        base = now.strftime("IMG_%Y%m%d_%H%M%S")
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
        if gps_fix is not None:
            exif[0x8825] = self.build_gps_ifd(gps_fix)

        img.save(out_path, format="JPEG", quality=92, exif=exif.tobytes())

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

    def autofocus_sweep(self, roi_norm: tuple[float, float] = (0.5, 0.5)) -> Optional[tuple[int, float]]:
        """Run coarse-to-fine contrast autofocus sweep using dw9714 VCM lens."""
        if not self.focus.available or self._af_running:
            return None
        self._af_running = True
        try:
            def score_at(pos: int) -> float:
                self.focus.set_focus(pos)
                t_set = time.monotonic() + 0.055
                frame = self.get_latest_frame(min_timestamp=t_set, timeout=0.6)
                if not frame:
                    return 0.0
                rgb, w, h, _ = frame
                arr = np.frombuffer(rgb, dtype=np.uint8, count=w * h * 3).reshape((h, w, 3))
                cx = int(max(0.15, min(0.85, roi_norm[0])) * w)
                cy = int(max(0.15, min(0.85, roi_norm[1])) * h)
                rw = max(64, w // 4)
                rh = max(64, h // 4)
                x0 = max(0, cx - rw // 2)
                y0 = max(0, cy - rh // 2)
                patch = arr[y0:min(h, y0 + rh), x0:min(w, x0 + rw)]
                gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
                return float(cv2.Laplacian(gray, cv2.CV_64F).var())

            coarse_positions = [0, 128, 256, 384, 512, 640, 768, 896, 1020]
            best_pos = self.focus.get_focus() or 256
            best_score = -1.0
            for pos in coarse_positions:
                sc = score_at(pos)
                if sc > best_score:
                    best_score = sc
                    best_pos = pos

            fine_start = max(self.focus.min_val, best_pos - 72)
            fine_end = min(self.focus.max_val, best_pos + 72)
            for pos in range(fine_start, fine_end + 1, 24):
                sc = score_at(pos)
                if sc > best_score:
                    best_score = sc
                    best_pos = pos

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
            base = now.strftime("VID_%Y%m%d_%H%M%S")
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

            pipe_desc = (
                f'pipewiresrc target-object="{cam.node_name}" do-timestamp=true name=src ! '
                f'video/x-raw,width={w},height={h} ! '
                f'videoconvert ! '
                f'videobalance name=bal brightness={self.brightness:.3f} contrast={self.contrast:.3f} saturation={self.saturation:.3f} ! '
                f'videoflip name=flip method={flip_method} ! '
                f'videocrop name=crop top={top} bottom={bottom} left={left} right={right} ! '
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
            self._launch_pipeline(pipe_desc)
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

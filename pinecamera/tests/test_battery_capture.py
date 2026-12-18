"""Regression tests for PineCamera battery-safe capture, flash ordering, memory usage, and QR thread safety."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PIL import Image

from pinecamera.color_calib import apply_color_pipeline
from pinecamera.hardware import BatteryPowerMonitor, CameraInfo, FlashController, FocusController
from pinecamera.pipeline import CameraPipeline
from pinecamera.qr import ZBAR_CFG_ENABLE, ZBAR_DATABAR, ZBAR_DATABAR_EXP, QRScanner


def _make_mock_battery_dir(
    root: str,
    status: str,
    capacity: int,
    voltage_uv: int,
) -> str:
    bdir = os.path.join(root, "rk818-battery")
    os.makedirs(bdir, exist_ok=True)
    with open(os.path.join(bdir, "type"), "w", encoding="utf-8") as fh:
        fh.write("Battery\n")
    with open(os.path.join(bdir, "status"), "w", encoding="utf-8") as fh:
        fh.write(f"{status}\n")
    with open(os.path.join(bdir, "capacity"), "w", encoding="utf-8") as fh:
        fh.write(f"{capacity}\n")
    with open(os.path.join(bdir, "voltage_now"), "w", encoding="utf-8") as fh:
        fh.write(f"{voltage_uv}\n")
    return root


def _read_rss_kb() -> int:
    with open("/proc/self/status", "r", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def _fake_rear_camera() -> CameraInfo:
    return CameraInfo(
        node_name="libcamera_input.rear",
        camera_path="/base/i2c/imx258@1a",
        label="Rear Camera",
        facing="rear",
        sensor="imx258",
        sensor_rotation=270,
        supported_resolutions=["1280x720", "2104x1560", "4208x3120"],
        default_resolution="1280x720",
        has_flash=True,
        has_focus=False,
    )


class BatteryPowerMonitorTests(unittest.TestCase):
    def test_charging_and_discharging_thresholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _make_mock_battery_dir(tmp, "Charging", 60, 3950000)
            mon = BatteryPowerMonitor(power_supply_dir=tmp, cache_ttl=0.0)
            self.assertFalse(mon.is_on_battery())
            self.assertFalse(mon.is_low_power_battery())
            self.assertEqual(mon.recommended_worker_threads(), 2)
            self.assertEqual(mon.recommended_preview_fps(), 20)

            _make_mock_battery_dir(tmp, "Discharging", 75, 3920000)
            mon = BatteryPowerMonitor(power_supply_dir=tmp, cache_ttl=0.0)
            self.assertTrue(mon.is_on_battery())
            self.assertFalse(mon.is_low_power_battery())
            self.assertEqual(mon.recommended_worker_threads(), 1)
            self.assertEqual(mon.recommended_preview_fps(), 15)

            _make_mock_battery_dir(tmp, "Discharging", 50, 3550000)
            mon = BatteryPowerMonitor(power_supply_dir=tmp, cache_ttl=0.0)
            self.assertTrue(mon.is_on_battery())
            self.assertTrue(mon.is_low_power_battery())

            _make_mock_battery_dir(tmp, "Discharging", 20, 3850000)
            mon = BatteryPowerMonitor(power_supply_dir=tmp, cache_ttl=0.0)
            self.assertTrue(mon.is_low_power_battery())


class FlashAndBatteryCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name
        self.sysfs_dir = os.path.join(self.tmp_dir, "sysfs")
        _make_mock_battery_dir(self.sysfs_dir, "Discharging", 40, 3600000)
        self.out_dir = os.path.join(self.tmp_dir, "photos")
        os.makedirs(self.out_dir, exist_ok=True)

        self.flash_file = os.path.join(self.tmp_dir, "flash_brightness")
        with open(self.flash_file, "w", encoding="utf-8") as fh:
            fh.write("0\n")

        self.flash = FlashController(path=self.flash_file)
        self.focus = FocusController.__new__(FocusController)
        self.focus._lock = threading.Lock()
        self.focus.subdev = None
        self.focus.min_val = 0
        self.focus.max_val = 1023
        self.focus.default_val = 0
        self.focus.available = False

        self.battery = BatteryPowerMonitor(power_supply_dir=self.sysfs_dir, cache_ttl=0.0)
        self.pipeline = CameraPipeline(flash=self.flash, focus=self.focus, battery=self.battery)
        self.pipeline.camera = _fake_rear_camera()
        self.pipeline.resolution = "4208x3120"
        self.pipeline._restore_preview_on_main = mock.Mock()

    def tearDown(self) -> None:
        self.flash.cleanup()
        self._tmp.cleanup()

    def test_strobe_turns_off_before_cpu_postprocessing_and_low_battery_uses_single_worker(self) -> None:
        events: list[str] = []
        observed_workers: list[int | None] = []
        observed_keeps: list[int] = []

        orig_strobe_on = self.flash.strobe_on
        orig_strobe_off = self.flash.strobe_off

        def rec_on() -> bool:
            events.append("strobe_on")
            return orig_on_result() if False else orig_strobe_on()

        def rec_off() -> bool:
            events.append("strobe_off")
            return orig_strobe_off()

        def fake_capture(cam_path, width, height, **kwargs):
            events.append(f"capture_{width}x{height}_keep={kwargs.get('keep')}")
            observed_keeps.append(int(kwargs.get("keep", 1)))
            return [np.full((1560, 2104, 3), 120, dtype=np.uint8)]

        def tracked_merge(frames, target_w=4208, target_h=3120, upscale=True):
            events.append("merge")
            return CameraPipeline._merge_frames_to_full_res(frames, target_w, target_h, upscale=upscale)

        def tracked_color(rgb, **kwargs):
            events.append(f"color_workers={kwargs.get('max_workers')}")
            observed_workers.append(kwargs.get("max_workers"))
            return apply_color_pipeline(rgb, **kwargs)

        with (
            mock.patch.object(self.flash, "strobe_on", side_effect=rec_on),
            mock.patch.object(self.flash, "strobe_off", side_effect=rec_off),
            mock.patch.object(self.pipeline, "_capture_libcamera_nv12_frames", side_effect=fake_capture),
            mock.patch.object(self.pipeline, "_merge_frames_to_full_res", side_effect=tracked_merge),
            mock.patch("pinecamera.pipeline.apply_color_pipeline", side_effect=tracked_color),
            mock.patch("shutil.which", return_value=None),
        ):
            out_path = self.pipeline.capture_photo(output_dir=self.out_dir, flash_mode="on")

        self.assertTrue(os.path.exists(out_path))
        self.assertEqual(observed_keeps, [1], "Low-battery capture should request single-frame eco burst")
        self.assertEqual(observed_workers, [1], "Battery capture should cap strip worker pool to 1 thread")
        self.assertIn("strobe_on", events)
        self.assertIn("strobe_off", events)
        self.assertLess(
            events.index("strobe_off"),
            events.index("merge"),
            f"Flash strobe must turn off before merge/post-processing! Events: {events}",
        )
        self.assertLess(
            events.index("strobe_off"),
            events.index("color_workers=1"),
            f"Flash strobe must turn off before color calibration! Events: {events}",
        )
        self.assertEqual(Path(self.flash_file).read_text().strip(), "0")

    def test_consecutive_5_shots_13mp_memory_bounded_and_valid_exif(self) -> None:
        base_frame = np.full((1560, 2104, 3), 135, dtype=np.uint8)
        base_frame[400:900, 600:1300] = (180, 120, 90)
        rss_samples: list[int] = []

        def fake_capture(*_args, **_kwargs):
            return [base_frame.copy()]

        with (
            mock.patch.object(self.pipeline, "_capture_libcamera_nv12_frames", side_effect=fake_capture),
            mock.patch("shutil.which", return_value=None),
        ):
            for idx in range(5):
                out_path = self.pipeline.capture_photo(output_dir=self.out_dir, flash_mode="off")
                with Image.open(out_path) as im:
                    # Rear imx258 in portrait ("normal") saves upright 3120x4208 matching live preview
                    self.assertEqual(im.size, (3120, 4208))
                    exif = im.getexif()
                    self.assertEqual(exif.get(271), "PINE64")
                    self.assertEqual(exif.get(274), 1)
                    self.assertEqual(exif.get(305), "PineCamera")
                rss_samples.append(_read_rss_kb())
                # Small pause to ensure distinct timestamps/filenames without delaying suite
                time.sleep(0.02)

        growth_kb = rss_samples[-1] - rss_samples[1]
        self.assertLess(
            growth_kb,
            40 * 1024,
            f"RSS grew too much across 13MP captures (KB): {rss_samples}",
        )

    def test_cv_threads_restored_after_apply_color_pipeline(self) -> None:
        cv2.setNumThreads(3)
        img = np.full((1200, 1600, 3), 128, dtype=np.uint8)
        _ = apply_color_pipeline(img, color_calib=True, is_rear_imx258=True, max_workers=1)
        self.assertEqual(cv2.getNumThreads(), 3)
        cv2.setNumThreads(0)


class PreviewPipelineAndRaceTests(unittest.TestCase):
    def test_preview_pipeline_gstreamer_caps_compile(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        for fmt in ("YV12", "NV12"):
            desc = (
                f"videotestsrc num-buffers=2 ! video/x-raw,format={fmt},width=1280,height=720,framerate=30/1 ! "
                "videorate drop-only=true ! video/x-raw,width=1280,height=720,framerate=15/1 ! "
                "videobalance name=bal brightness=0.0 contrast=1.0 saturation=1.0 hue=0.0 ! "
                "videoflip name=flip method=none ! "
                "videocrop name=crop top=0 bottom=0 left=0 right=0 ! "
                "videoconvert ! video/x-raw,format=BGRx ! fakesink"
            )
            pipe = Gst.parse_launch(desc)
            pipe.set_state(Gst.State.PLAYING)
            msg = pipe.get_bus().timed_pop_filtered(
                3 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR
            )
            pipe.set_state(Gst.State.NULL)
            pipe.get_state(Gst.SECOND)
            self.assertIsNotNone(msg, f"Timeout waiting for EOS on {fmt}")
            self.assertEqual(msg.type, Gst.MessageType.EOS)

    def test_get_latest_frame_now_returns_none_when_locked_or_closing(self) -> None:
        flash = FlashController(path="/nonexistent/flash")
        focus = FocusController.__new__(FocusController)
        focus._lock = threading.Lock()
        focus.available = False
        pipe = CameraPipeline(flash=flash, focus=focus)
        pipe._sink_elem = object()
        pipe._pipeline = object()
        with pipe._lock:
            # While another thread stops or captures under _lock, get_latest_frame_now must not contend
            res: list[object] = []
            t = threading.Thread(target=lambda: res.append(pipe.get_latest_frame_now()))
            t.start()
            t.join(timeout=1.0)
            self.assertEqual(res, [None])
        pipe._closing.set()
        self.assertIsNone(pipe.get_latest_frame_now())

    def test_qr_scanner_disables_databar_and_handles_concurrent_close(self) -> None:
        fake_lib = mock.MagicMock()
        fake_lib.zbar_image_scanner_create.return_value = 0x1234
        fake_lib.zbar_image_create.return_value = 0x5678
        fake_lib.zbar_scan_image.return_value = 0
        with mock.patch("pinecamera.qr.ctypes.CDLL", return_value=fake_lib):
            scanner = QRScanner()
            fake_lib.zbar_image_scanner_set_config.assert_any_call(
                0x1234, ZBAR_DATABAR, ZBAR_CFG_ENABLE, 0
            )
            fake_lib.zbar_image_scanner_set_config.assert_any_call(
                0x1234, ZBAR_DATABAR_EXP, ZBAR_CFG_ENABLE, 0
            )

            rgb = np.zeros((720, 1280, 3), dtype=np.uint8).tobytes()
            errors: list[Exception] = []

            def worker() -> None:
                try:
                    for _ in range(15):
                        scanner.scan_rgb_frame(rgb, 1280, 720, aggressive=False)
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(3)]
            for t in threads:
                t.start()
            time.sleep(0.01)
            scanner.close()
            for t in threads:
                t.join(timeout=2.0)

            self.assertEqual(errors, [])
            fake_lib.zbar_image_scanner_destroy.assert_called_once_with(0x1234)


class SavedOrientationTests(unittest.TestCase):
    """Ensure saved JPEG pixel orientation always matches the live gtk4paintablesink preview."""

    @staticmethod
    def _make_scene_in_sensor_coords(raw_w: int, raw_h: int, display_orient: str, flip_method: str, mirror_after: bool = False) -> np.ndarray:
        """Synthesize a landscape sensor frame whose preview transformation puts BLUE-sky on TOP and RED-dot on RIGHT-BOTTOM."""
        # Construct desired UPRIGHT preview image first (portrait if total rotation swaps axes)
        swap_axes = (display_orient in ("rotate-90", "rotate-270")) ^ (
            flip_method in ("clockwise", "counterclockwise", "upper-left-diagonal", "upper-right-diagonal")
        )
        disp_w, disp_h = (raw_h, raw_w) if swap_axes else (raw_w, raw_h)
        target = np.zeros((disp_h, disp_w, 3), dtype=np.uint8)
        target[: disp_h // 4, :, :] = (40, 120, 240)       # Sky band on TOP
        target[disp_h - disp_h // 4 :, disp_w - disp_w // 4 :, :] = (240, 30, 30)  # Red block BOTTOM-RIGHT

        # Invert display_orient -> invert videoflip to recover raw sensor frame
        if mirror_after:
            target = np.fliplr(target)
        pil_inv = Image.fromarray(target)
        if display_orient == "rotate-90":
            pil_inv = pil_inv.transpose(Image.Transpose.ROTATE_90)
        elif display_orient == "rotate-270":
            pil_inv = pil_inv.transpose(Image.Transpose.ROTATE_270)
        elif display_orient == "rotate-180":
            pil_inv = pil_inv.transpose(Image.Transpose.ROTATE_180)
        after_flip = np.array(pil_inv)

        inv_map = {
            "none": "none",
            "rotate-180": "rotate-180",
            "clockwise": "counterclockwise",
            "counterclockwise": "clockwise",
            "horizontal-flip": "horizontal-flip",
            "vertical-flip": "vertical-flip",
            "upper-left-diagonal": "upper-left-diagonal",
            "upper-right-diagonal": "upper-right-diagonal",
        }
        return CameraPipeline._apply_flip_crop_balance(
            after_flip, inv_map[flip_method], 1.0, 0.0, 1.0, 1.0
        )

    def _run_orientation_case(self, facing: str, sensor_rot: int, dev_orient: str, mirror_saved: bool = False) -> None:
        cam = CameraInfo(
            node_name=f"libcamera_{facing}",
            camera_path=f"/base/{facing}",
            label=facing,
            facing=facing,
            sensor="imx258" if facing == "rear" else "ov8858",
            sensor_rotation=sensor_rot,
            supported_resolutions=["1280x720", "2104x1560", "4208x3120"],
            default_resolution="1280x720",
            has_flash=False,
            has_focus=False,
        )
        flash = FlashController(path="/nonexistent/flash")
        focus = FocusController.__new__(FocusController)
        focus._lock = threading.Lock()
        focus.available = False
        pipe = CameraPipeline(flash=flash, focus=focus)
        pipe.camera = cam
        pipe.color_calibration = False
        pipe.device_orientation = dev_orient
        pipe.rotation_override = "auto"
        pipe.resolution = "1280x720"
        pipe.preview_resolution = "1280x720"

        disp_orient = pipe.get_display_image_orientation(cam)
        flip_method = pipe.get_effective_flip_method(cam)
        raw_sensor = self._make_scene_in_sensor_coords(320, 180, disp_orient, flip_method, mirror_after=False)
        preview_post_flip = CameraPipeline._apply_flip_crop_balance(raw_sensor, flip_method, 1.0, 0.0, 1.0, 1.0)

        with tempfile.TemporaryDirectory() as out_dir:
            with (
                mock.patch.object(
                    pipe,
                    "get_latest_frame",
                    return_value=(preview_post_flip.tobytes(), preview_post_flip.shape[1], preview_post_flip.shape[0], 1.0),
                ),
                mock.patch("shutil.which", return_value=None),
            ):
                out_path = pipe.capture_photo(output_dir=out_dir, mirror_saved_front=mirror_saved)

            with Image.open(out_path) as saved:
                arr = np.array(saved)
                expected_portrait = dev_orient in ("normal", "bottom-up")
                if expected_portrait:
                    self.assertLess(arr.shape[1], arr.shape[0], f"{facing} {dev_orient} expected portrait, got {arr.shape}")
                else:
                    self.assertGreater(arr.shape[1], arr.shape[0], f"{facing} {dev_orient} expected landscape, got {arr.shape}")

                h, w = arr.shape[:2]
                # Sky (high blue, low red) must always be at TOP edge, never left/right/bottom!
                top_b = float(arr[: h // 8, :, 2].mean())
                bot_b = float(arr[-h // 8 :, :, 2].mean())
                self.assertGreater(top_b, 200.0, f"{facing} {dev_orient}: sky not at TOP (top_b={top_b})")
                self.assertLess(bot_b, 80.0, f"{facing} {dev_orient}: sky leaked to bottom")

                # Front camera un-mirrors horizontally on save unless mirror_saved_front=True
                br_red = float(arr[-h // 6 :, -w // 6 :, 0].mean())
                bl_red = float(arr[-h // 6 :, : w // 6, 0].mean())
                if facing == "front" and not mirror_saved:
                    self.assertGreater(bl_red, 200.0, f"front un-mirror {dev_orient} should move marker left")
                    self.assertLess(br_red, 40.0)
                else:
                    self.assertGreater(br_red, 200.0, f"{facing} {dev_orient} marker should remain bottom-right")
                    self.assertLess(bl_red, 40.0)

    def test_rear_and_front_saved_orientation_matches_preview_across_all_rotations(self) -> None:
        for orient in ("normal", "left-up", "right-up", "bottom-up"):
            self._run_orientation_case("rear", 270, orient)
            self._run_orientation_case("front", 90, orient, mirror_saved=False)
        self._run_orientation_case("front", 90, "normal", mirror_saved=True)

    def test_stream_tag_overrides_sensor_rotation_fallback(self) -> None:
        cam = _fake_rear_camera()
        flash = FlashController(path="/nonexistent/flash")
        focus = FocusController.__new__(FocusController)
        focus._lock = threading.Lock()
        focus.available = False
        pipe = CameraPipeline(flash=flash, focus=focus)
        pipe.camera = cam
        self.assertEqual(pipe.get_display_image_orientation(cam), "rotate-90")
        pipe._stream_image_orientation = "rotate-180"
        self.assertEqual(pipe.get_display_image_orientation(cam), "rotate-180")

    def test_sd_storage_resolution_and_config_roundtrip(self) -> None:
        from pinecamera.pipeline import (
            PICTURES_DIR,
            VIDEOS_DIR,
            load_camera_config,
            resolve_media_dirs,
            save_camera_config,
        )

        with tempfile.TemporaryDirectory() as tmpd:
            sd_root = os.path.join(tmpd, "sd")
            os.makedirs(sd_root, exist_ok=True)
            cfg_dir = os.path.join(tmpd, "cfg")
            with mock.patch.dict(
                os.environ,
                {"PINECAMERA_CONFIG_DIR": cfg_dir, "PINECAMERA_SD_DIR": sd_root},
            ):
                p_int, v_int, using_int = resolve_media_dirs("internal")
                self.assertEqual((p_int, v_int, using_int), (PICTURES_DIR, VIDEOS_DIR, False))

                p_sd, v_sd, using_sd = resolve_media_dirs("sd")
                self.assertEqual(
                    (p_sd, v_sd, using_sd),
                    (
                        os.path.join(sd_root, "Pictures", "Camera"),
                        os.path.join(sd_root, "Videos", "Camera"),
                        True,
                    ),
                )

                save_camera_config({"storage": "sd"})
                self.assertEqual(load_camera_config()["storage"], "sd")

            p_miss, v_miss, using_miss = resolve_media_dirs(
                "sd", sd_root=os.path.join(tmpd, "missing_sd")
            )
            self.assertEqual((p_miss, v_miss, using_miss), (PICTURES_DIR, VIDEOS_DIR, False))


class FocusControllerBindingTests(unittest.TestCase):
    def test_bind_for_camera_separates_imx519_imx376_and_front(self) -> None:
        from pinecamera.hardware import FocusController

        fake_names = {
            "/sys/class/video4linux/v4l-subdev19/name": "imx519 16-001a\n",
            "/sys/class/video4linux/v4l-subdev21/name": "lc898217xc 17-0074\n",
        }

        def _fake_open(path, *args, **kwargs):
            if path in fake_names:
                return mock.mock_open(read_data=fake_names[path])()
            raise OSError(path)

        def _fake_exists(path: str) -> bool:
            return path in ("/dev/v4l-subdev19", "/dev/v4l-subdev21")

        def _fake_run(cmd, *args, **kwargs):
            dev = cmd[2] if len(cmd) > 2 else ""
            if dev == "/dev/v4l-subdev19":
                out = "focus_absolute 0x009a090a (int) : min=0 max=1023 step=1 default=256 value=256\n"
            elif dev == "/dev/v4l-subdev21":
                out = "focus_absolute 0x009a090a (int) : min=0 max=2047 step=1 default=0 value=0\n"
            else:
                out = ""
            return mock.Mock(returncode=0, stdout=out)

        cam_519 = CameraInfo(
            node_name="pw_519",
            camera_path="/base/camera@1a",
            label="Rear (imx519)",
            facing="rear",
            sensor="imx519",
        )
        cam_376 = CameraInfo(
            node_name="pw_376",
            camera_path="/base/camera@10",
            label="Rear (imx376)",
            facing="rear",
            sensor="imx376",
        )
        cam_front = CameraInfo(
            node_name="pw_371",
            camera_path="/base/front",
            label="Front",
            facing="front",
            sensor="imx371",
        )

        with (
            mock.patch("glob.glob", return_value=list(fake_names.keys())),
            mock.patch("builtins.open", side_effect=_fake_open),
            mock.patch("os.path.exists", side_effect=_fake_exists),
            mock.patch("shutil.which", return_value="/usr/bin/v4l2-ctl"),
            mock.patch("subprocess.run", side_effect=_fake_run),
        ):
            fc = FocusController()
            self.assertTrue(fc.bind_for_camera(cam_519))
            self.assertEqual(fc.subdev, "/dev/v4l-subdev19")
            self.assertEqual((fc.min_val, fc.max_val, fc.default_val), (0, 1023, 256))

            self.assertTrue(fc.bind_for_camera(cam_376))
            self.assertEqual(fc.subdev, "/dev/v4l-subdev21")
            self.assertEqual((fc.min_val, fc.max_val, fc.default_val), (0, 2047, 0))

            self.assertFalse(fc.bind_for_camera(cam_front))
            self.assertIsNone(fc.subdev)
            self.assertFalse(fc.available)


class ViewfinderAspectAndFilenameTests(unittest.TestCase):
    def test_preview_resolution_matches_aspect_ratio(self) -> None:
        self.assertEqual(CameraPipeline.preview_resolution_for("1280x720"), "1280x720")
        self.assertEqual(CameraPipeline.preview_resolution_for("1920x1080"), "1280x720")
        self.assertEqual(CameraPipeline.preview_resolution_for("3840x2160"), "1280x720")
        self.assertEqual(CameraPipeline.preview_resolution_for("1600x1200"), "1024x768")
        self.assertEqual(CameraPipeline.preview_resolution_for("2320x1744"), "1024x768")
        self.assertEqual(CameraPipeline.preview_resolution_for("2584x1940"), "1024x768")
        self.assertEqual(CameraPipeline.preview_resolution_for("4648x3496"), "1024x768")
        self.assertEqual(CameraPipeline.preview_resolution_for("4208x3120"), "1024x768")

    def test_camera_filename_tag_and_saved_photo_name(self) -> None:
        cam_519 = CameraInfo(
            node_name="pw_519",
            camera_path="/base/camera@1a",
            label="Rear (imx519)",
            facing="rear",
            sensor="imx519",
            supported_resolutions=["1280x720", "4648x3496"],
            default_resolution="1280x720",
        )
        cam_fallback = CameraInfo(
            node_name="pw_front",
            camera_path="/base/front",
            label="Front",
            facing="front",
            sensor="",
        )
        self.assertEqual(CameraPipeline.camera_filename_tag(cam_519), "imx519")
        self.assertEqual(CameraPipeline.camera_filename_tag(cam_fallback), "front")

        pipe = CameraPipeline(
            flash=mock.MagicMock(available=False),
            focus=mock.MagicMock(available=False),
            battery=BatteryPowerMonitor(power_supply_dir="/nonexistent"),
        )
        pipe.camera = cam_519
        pipe.resolution = "1280x720"
        pipe.preview_resolution = "1280x720"
        pipe.color_calibration = False
        frame = (bytes(64 * 48 * 3), 64, 48, 1.0)
        with tempfile.TemporaryDirectory() as tmpd:
            with mock.patch.object(pipe, "get_latest_frame", return_value=frame):
                out_path = pipe.capture_photo(output_dir=tmpd)
            fname = os.path.basename(out_path)
            self.assertRegex(fname, r"^IMG_\d{8}_\d{6}_imx519\.jpg$")

    def test_imx371_uses_fullsensor_libcamera_preview_and_capture(self) -> None:
        cam_371 = CameraInfo(
            node_name="pw_371",
            camera_path="/base/soc@0/cci@ac4a000/i2c-bus@0/camera@10",
            label="Front Camera",
            facing="front",
            sensor="imx371",
            sensor_rotation=90,
            supported_resolutions=["1280x720", "1600x1200", "4648x3496"],
            default_resolution="1600x1200",
        )
        self.assertTrue(CameraPipeline._uses_fullsensor_libcamera_preview(cam_371))
        self.assertEqual(CameraPipeline._sensor_orientation_videoflip(cam_371), "counterclockwise")
        self.assertEqual(cam_371.flip_method("auto", True, "normal"), "vertical-flip")
        self.assertEqual(cam_371.flip_method("auto", False, "normal"), "none")

        cam_519 = CameraInfo(
            node_name="pw_519",
            camera_path="/base/soc@0/cci@ac4a000/i2c-bus@0/camera@1a",
            label="Rear Camera (imx519)",
            facing="rear",
            sensor="imx519",
            sensor_rotation=90,
            supported_resolutions=["1280x720", "2320x1744", "4648x3496"],
            default_resolution="1280x720",
        )
        self.assertEqual(CameraPipeline._fullfov_libcamera_mode(cam_519), (2320, 1744))
        pipe_rear = CameraPipeline(
            flash=mock.MagicMock(available=False),
            focus=mock.MagicMock(available=False),
            battery=BatteryPowerMonitor(power_supply_dir="/nonexistent"),
        )
        launched_rear: list[str] = []
        with mock.patch.object(pipe_rear, "_launch_pipeline", side_effect=lambda d, **_: launched_rear.append(d)):
            pipe_rear.start_preview(cam_519, resolution="4648x3496")
        self.assertEqual(pipe_rear.preview_resolution, "1024x768")
        self.assertIn("libcamerasrc", launched_rear[0])
        self.assertIn("width=[2304,2320],height=[1736,1744]", launched_rear[0])
        self.assertIn("videoscale method=0", launched_rear[0])
        self.assertIn("videoflip method=counterclockwise", launched_rear[0])

        pipe = CameraPipeline(
            flash=mock.MagicMock(available=False),
            focus=mock.MagicMock(available=False),
            battery=BatteryPowerMonitor(power_supply_dir="/nonexistent"),
        )
        launched: list[tuple[str, object]] = []
        with mock.patch.object(
            pipe,
            "_launch_pipeline",
            side_effect=lambda d, **kw: launched.append((d, kw.get("qb_camera_path"))),
        ):
            pipe.start_preview(cam_371, resolution="1600x1200")
        self.assertEqual(pipe.preview_resolution, "1160x872")
        self.assertEqual(len(launched), 1)
        desc, qb_path = launched[0]
        self.assertEqual(qb_path, cam_371.camera_path)
        self.assertIn("appsrc name=qbsrc", desc)
        self.assertIn("width=1160,height=872", desc)
        self.assertIn("videoflip method=counterclockwise", desc)

        # Synthetic Quad-Bayer pure-red scene (R=200, G=40, B=40 in 4x4 layout) recovers saturated red
        synth = np.full((64, 64, 3), 40, dtype=np.uint8)
        synth[0::4, 0::4, 0] = 200
        synth[1::4, 1::4, 2] = 200
        preview_rgb, _ = CameraPipeline._decode_imx371_quad_bayer_preview(synth, is_bgr=False)
        self.assertEqual(preview_rgb.shape, (16, 16, 3))
        self.assertGreater(float(preview_rgb[:, :, 0].mean()), float(preview_rgb[:, :, 1].mean()) + 40.0)
        still_rgb = CameraPipeline._decode_imx371_quad_bayer_still(synth)
        self.assertEqual(still_rgb.shape, (32, 32, 3))
        self.assertGreater(float(still_rgb[:, :, 0].mean()), float(still_rgb[:, :, 1].mean()) + 40.0)

    def test_autofocus_golden_section_converges_fast(self) -> None:
        cam_519 = CameraInfo(
            node_name="pw_519",
            camera_path="/base/camera@1a",
            label="Rear (imx519)",
            facing="rear",
            sensor="imx519",
        )
        focus = mock.MagicMock(available=True, min_val=0, max_val=1023, default_val=256)
        focus.get_focus.return_value = 256
        calls: list[int] = []
        focus.set_focus.side_effect = lambda p: calls.append(int(p))
        pipe = CameraPipeline(
            flash=mock.MagicMock(available=False),
            focus=focus,
            battery=BatteryPowerMonitor(power_supply_dir="/nonexistent"),
        )
        pipe.camera = cam_519
        dummy_frame = (bytes(64 * 64 * 3), 64, 64, 1.0)
        target_peak = 420

        def _fake_score(_patch):
            pos = calls[-1] if calls else 256
            return 100.0 / (1.0 + ((pos - target_peak) / 40.0) ** 2)

        with (
            mock.patch.object(pipe, "get_latest_frame", return_value=dummy_frame),
            mock.patch.object(pipe, "_compute_focus_score", side_effect=_fake_score),
            mock.patch("pinecamera.pipeline.time.sleep", return_value=None),
        ):
            res = pipe.autofocus_sweep()
        self.assertIsNotNone(res)
        best_pos, _best_score = res
        self.assertLessEqual(abs(best_pos - target_peak), 20)
        # Coarse (6) + golden section (~7) + anti-hysteresis approach + final set_focus <= 16 calls
        self.assertLessEqual(len(calls), 16)


if __name__ == "__main__":
    unittest.main()

"""GTK4 + Libadwaita responsive portrait & landscape UI for PineCamera."""

from __future__ import annotations

import math
import os
import signal
import subprocess
import threading
import time
import urllib.parse
from typing import Optional

import cairo
import gi
import numpy as np
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from . import APP_ID, APP_NAME
from .color_calib import WB_PRESET_CHOICES, get_cv2
from .gps import GPSFix, LocationProvider
from .hardware import (
    FOCUS_MODE_CHOICES,
    FOCUS_MODE_PRESETS,
    REAR_SHUTTER_CHOICES,
    CameraInfo,
    FlashController,
    FocusController,
    FrontExposureHelper,
    OrientationMonitor,
    RearCameraController,
    discover_cameras,
    play_shutter_sound,
    resolution_label,
)
from .pipeline import (
    PICTURES_DIR,
    VIDEOS_DIR,
    CameraPipeline,
    get_sd_mount_dir,
    is_sd_card_available,
    load_camera_config,
    resolve_media_dirs,
    save_camera_config,
)
from .qr import QRScanner, extract_web_url


class GalleryDialog(Adw.Dialog):
    """In-app media viewer for captured photos and videos."""

    def __init__(self, parent_win: "CameraWindow") -> None:
        super().__init__()
        self.parent_win = parent_win
        self.set_title("Gallery")
        pw = max(320, parent_win.get_width() or 360)
        ph = max(300, parent_win.get_height() or 600)
        self.set_content_width(min(680, max(320, pw - 20)))
        self.set_content_height(min(640, max(300, ph - 20)))

        self.items: list[str] = self._collect_media()
        self.index = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title_label = Gtk.Label(label="Gallery")
        header.set_title_widget(self.title_label)

        self.del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete")
        self.del_btn.connect("clicked", self._on_delete)
        header.pack_end(self.del_btn)

        self.open_btn = Gtk.Button(icon_name="external-link-symbolic", tooltip_text="Open Externally")
        self.open_btn.connect("clicked", self._on_open_external)
        header.pack_start(self.open_btn)
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)

        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN)
        self.picture.set_vexpand(True)
        self.picture.set_hexpand(True)

        self.video_badge = Gtk.Label(label="")
        self.video_badge.add_css_class("title-4")
        self.video_badge.set_visible(False)

        self.meta_label = Gtk.Label(label="")
        self.meta_label.set_wrap(True)
        self.meta_label.add_css_class("dim-label")

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        nav.set_halign(Gtk.Align.CENTER)
        self.prev_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self.prev_btn.connect("clicked", lambda *_: self._step(-1))
        self.count_label = Gtk.Label(label="0 / 0")
        self.next_btn = Gtk.Button(icon_name="go-next-symbolic")
        self.next_btn.connect("clicked", lambda *_: self._step(1))
        nav.append(self.prev_btn)
        nav.append(self.count_label)
        nav.append(self.next_btn)

        box.append(self.picture)
        box.append(self.video_badge)
        box.append(self.meta_label)
        box.append(nav)
        toolbar.set_content(box)
        self.set_child(toolbar)

        self._render()

    @staticmethod
    def _collect_media() -> list[str]:
        roots: list[tuple[str, tuple[str, ...]]] = [
            (PICTURES_DIR, (".jpg", ".jpeg", ".png")),
            (VIDEOS_DIR, (".mp4", ".mkv", ".webm")),
        ]
        if is_sd_card_available():
            sd_root = get_sd_mount_dir()
            roots.extend([
                (os.path.join(sd_root, "Pictures", "Camera"), (".jpg", ".jpeg", ".png")),
                (os.path.join(sd_root, "Videos", "Camera"), (".mp4", ".mkv", ".webm")),
            ])
        seen: set[str] = set()
        files: list[str] = []
        for folder, exts in roots:
            if os.path.isdir(folder):
                for name in os.listdir(folder):
                    if name.lower().endswith(exts):
                        full = os.path.join(folder, name)
                        if full not in seen:
                            seen.add(full)
                            files.append(full)
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return files

    def _step(self, delta: int) -> None:
        if not self.items:
            return
        self.index = max(0, min(len(self.items) - 1, self.index + delta))
        self._render()

    def _render(self) -> None:
        if not self.items:
            self.title_label.set_text("No Media")
            self.picture.set_paintable(None)
            self.video_badge.set_visible(True)
            self.video_badge.set_text("No photos or videos yet.")
            self.meta_label.set_text("")
            self.count_label.set_text("0 / 0")
            self.prev_btn.set_sensitive(False)
            self.next_btn.set_sensitive(False)
            self.del_btn.set_sensitive(False)
            self.open_btn.set_sensitive(False)
            return

        path = self.items[self.index]
        name = os.path.basename(path)
        size_kb = os.path.getsize(path) / 1024.0
        self.title_label.set_text(name)
        self.count_label.set_text(f"{self.index + 1} / {len(self.items)}")
        self.prev_btn.set_sensitive(self.index > 0)
        self.next_btn.set_sensitive(self.index < len(self.items) - 1)
        self.del_btn.set_sensitive(True)
        self.open_btn.set_sensitive(True)

        if path.lower().endswith((".jpg", ".jpeg", ".png")):
            self.video_badge.set_visible(False)
            self.picture.set_visible(True)
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file(path)
                tex = Gdk.Texture.new_for_pixbuf(pix)
                self.picture.set_paintable(tex)
                meta = f"{pix.get_width()}×{pix.get_height()}  •  {size_kb:.0f} KB"
                gps_text = self._read_photo_gps(path)
                if gps_text:
                    meta += f"  •  📍 {gps_text}"
                self.meta_label.set_text(meta)
            except Exception as e:
                self.meta_label.set_text(f"Error loading image: {e}")

    @staticmethod
    def _read_photo_gps(path: str) -> Optional[str]:
        """Parse EXIF 0x8825 GPS IFD into a compact display string."""
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                gps_ifd = exif.get_ifd(0x8825) if exif else None
                if not gps_ifd or 2 not in gps_ifd or 4 not in gps_ifd:
                    return None
                lat_dms = gps_ifd[2]
                lon_dms = gps_ifd[4]
                lat_ref = gps_ifd.get(1, "N")
                lon_ref = gps_ifd.get(3, "E")
                lat = float(lat_dms[0]) + float(lat_dms[1]) / 60.0 + float(lat_dms[2]) / 3600.0
                lon = float(lon_dms[0]) + float(lon_dms[1]) / 60.0 + float(lon_dms[2]) / 3600.0
                return f"{lat:.4f}° {lat_ref}, {lon:.4f}° {lon_ref}"
        except Exception:
            return None
        else:
            self.picture.set_visible(False)
            self.video_badge.set_visible(True)
            self.video_badge.set_text(f"🎬 Video Clip\n{name}")
            self.meta_label.set_text(f"{size_kb / 1024.0:.2f} MB  •  Tap external icon to play")

    def _on_open_external(self, *_args) -> None:
        if not self.items:
            return
        path = self.items[self.index]
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _on_delete(self, *_args) -> None:
        if not self.items:
            return
        path = self.items[self.index]
        dlg = Adw.AlertDialog(
            heading="Delete Media?",
            body=f"Permanently delete {os.path.basename(path)}?",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", self._confirm_delete, path)
        dlg.present(self)

    def _confirm_delete(self, _dlg: Adw.AlertDialog, resp: str, path: str) -> None:
        if resp != "delete":
            return
        try:
            os.remove(path)
        except OSError:
            pass
        self.items = self._collect_media()
        self.index = min(self.index, max(0, len(self.items) - 1))
        self._render()
        self.parent_win.refresh_thumbnail()


class CameraWindow(Adw.ApplicationWindow):
    """Main responsive portrait & landscape PineCamera viewfinder and control deck."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.add_css_class("pinecamera-window")
        self.set_default_size(360, 680)

        self.flash = FlashController()
        self.focus = FocusController()
        self.qr_scanner = QRScanner()
        self.cameras: list[CameraInfo] = discover_cameras()
        self.camera_index = 0

        self.mode = "photo"  # "photo" | "video"
        self.flash_mode = "off"  # "off" | "on" | "torch"
        self.timer_seconds = 0  # 0 | 3 | 5 | 10
        self.grid_mode = "off"  # "off" | "thirds" | "cross"
        self.qr_enabled = True
        self.qr_auto_open = True
        self.gps_enabled = True
        self.shutter_sound_enabled = True
        self.mic_enabled = True
        self.mirror_saved_front = False
        self.content_fit_cover = False
        self._config = load_camera_config()
        self.storage_location = self._config.get("storage", "internal")
        self._updating_storage_ui = False

        self._countdown_active = False
        self._capture_busy = False
        self._rec_start_time = 0.0
        self._rec_timer_id: Optional[int] = None
        self._qr_timer_id: Optional[int] = None
        self._watchdog_timer_id: Optional[int] = None
        self._countdown_timer_id: Optional[int] = None
        self._pause_timer_id: Optional[int] = None
        self._ae_timer_id: Optional[int] = None
        self._inhibit_cookie: int = 0
        self._ss_cookie: int = 0
        self._viewfinder_paused = False
        self._cleaned_up = False
        self._watchdog_recoveries = 0
        self._last_qr_text: str = ""
        self._last_qr_url: Optional[str] = None
        self._last_opened_qr_url: str = ""
        self._last_opened_qr_time: float = 0.0
        self._qr_scan_busy = False
        self._qr_hit_until = 0.0
        self._focus_reticle: Optional[tuple[float, float, float, str]] = None
        self._zoom_gesture_base = 1.0
        self._is_landscape: Optional[bool] = None
        self._suppress_rot_signal = False
        self._suppress_res_signal = False
        self._suppress_focus_signal = False
        self._suppress_focus_mode_signal = False
        self._suppress_wb_signal = False
        self._suppress_exp_signal = False
        self._suppress_gps_signal = False
        self._paintable_inv_handler_id: Optional[int] = None
        self._active_paintable: Optional[object] = None

        self.front_ae = FrontExposureHelper()
        self.rear_ctrl = RearCameraController()
        self.pipeline = CameraPipeline(
            flash=self.flash,
            focus=self.focus,
            on_paintable=self._on_pipeline_paintable,
            on_error=self._on_pipeline_error,
            on_stream_active=self._on_pipeline_stream_active,
        )

        self.orient_monitor = OrientationMonitor(on_change=self._on_sensor_orientation_changed)
        self.pipeline.device_orientation = self.orient_monitor.orientation
        self.location = LocationProvider(on_status_change=self._on_gps_status_changed)

        self._build_ui()
        self._setup_shortcuts()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_window_active_changed)
        self.connect("map", lambda *_a: self._inhibit_screensaver())

        # Detect initial monitor/window orientation before starting camera so startup uses one clean pipeline
        self._sync_initial_layout()
        self._inhibit_screensaver()

        if self.gps_enabled:
            self.location.start()

        if self.cameras:
            self._activate_camera(0)
            self._qr_timer_id = GLib.timeout_add(2000, self._poll_qr_scan)
            # Preload OpenCV silently in the background once the live viewfinder has started
            threading.Thread(target=get_cv2, daemon=True).start()
            self._watchdog_timer_id = GLib.timeout_add(3500, self._check_preview_health)
            self._ae_timer_id = GLib.timeout_add(600, self._poll_front_ae)
        else:
            self._show_toast("No cameras detected. Check PipeWire / libcamera.")

        self.refresh_thumbnail()

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.toast_overlay.set_child(self.root_box)
        self.set_content(self.toast_overlay)

        # Viewfinder Overlay
        vf_overlay = Gtk.Overlay()
        vf_overlay.add_css_class("viewfinder-container")
        vf_overlay.set_vexpand(True)
        vf_overlay.set_hexpand(True)

        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_can_shrink(True)
        self.picture.set_vexpand(True)
        self.picture.set_hexpand(True)
        vf_overlay.set_child(self.picture)

        # Reticle + Grid DrawingArea + Resize Listener
        self.grid_area = Gtk.DrawingArea()
        self.grid_area.set_can_target(False)
        self.grid_area.set_draw_func(self._draw_overlay)
        self.grid_area.connect("resize", self._on_viewport_resize)
        vf_overlay.add_overlay(self.grid_area)

        # Shutter flash effect
        self.shutter_flash_box = Gtk.Box()
        self.shutter_flash_box.add_css_class("shutter-flash")
        self.shutter_flash_box.set_can_target(False)
        self.shutter_flash_box.set_visible(False)
        vf_overlay.add_overlay(self.shutter_flash_box)

        # Countdown label
        self.countdown_label = Gtk.Label(label="")
        self.countdown_label.add_css_class("countdown-label")
        self.countdown_label.set_halign(Gtk.Align.CENTER)
        self.countdown_label.set_valign(Gtk.Align.CENTER)
        self.countdown_label.set_can_target(False)
        self.countdown_label.set_visible(False)
        vf_overlay.add_overlay(self.countdown_label)

        # Gestures on viewfinder (tap-to-focus + pinch-to-zoom)
        tap = Gtk.GestureClick()
        tap.connect("released", self._on_viewfinder_tap)
        self.picture.add_controller(tap)

        pinch = Gtk.GestureZoom()
        pinch.connect("begin", self._on_pinch_begin)
        pinch.connect("scale-changed", self._on_pinch_scale)
        self.picture.add_controller(pinch)

        # Top/Left control pill bar
        self.top_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.top_box.set_halign(Gtk.Align.FILL)
        self.top_box.set_valign(Gtk.Align.START)
        self.top_box.set_margin_top(10)
        self.top_box.set_margin_start(10)
        self.top_box.set_margin_end(10)

        self.top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.top_bar.add_css_class("top-bar-pill")
        self.top_bar.set_halign(Gtk.Align.CENTER)

        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())

        self.flash_btn = Gtk.Button(icon_name="flash-off-symbolic", tooltip_text="Flash: Off")
        self.flash_btn.add_css_class("overlay-icon-btn")
        self.flash_btn.connect("clicked", self._on_cycle_flash)
        if not theme.has_icon("flash-off-symbolic"):
            self.flash_btn.set_icon_name("weather-clear-night-symbolic")

        self.timer_btn = Gtk.Button(label="⏱")
        self.timer_btn.set_tooltip_text("Self-Timer: Off")
        self.timer_btn.add_css_class("overlay-icon-btn")
        self.timer_btn.connect("clicked", self._on_cycle_timer)

        self.grid_btn = Gtk.Button(icon_name="view-grid-symbolic", tooltip_text="Grid: Off")
        self.grid_btn.add_css_class("overlay-icon-btn")
        self.grid_btn.connect("clicked", self._on_cycle_grid)

        self.qr_btn = Gtk.Button(icon_name="qr-code-symbolic", tooltip_text="QR Scanner: On")
        self.qr_btn.add_css_class("overlay-icon-btn")
        self.qr_btn.add_css_class("active-toggle")
        if not theme.has_icon("qr-code-symbolic"):
            self.qr_btn.set_icon_name("edit-find-symbolic")
        self.qr_btn.connect("clicked", self._on_toggle_qr)

        self.gps_btn = Gtk.Button(icon_name="mark-location-symbolic", tooltip_text="GPS: Acquiring fix…")
        self.gps_btn.add_css_class("overlay-icon-btn")
        if not theme.has_icon("mark-location-symbolic"):
            self.gps_btn.set_icon_name("find-location-symbolic")
        self.gps_btn.connect("clicked", self._on_toggle_gps)

        self.orient_btn = Gtk.Button(icon_name="object-rotate-right-symbolic", tooltip_text="Orientation: Auto")
        self.orient_btn.add_css_class("overlay-icon-btn")
        self.orient_btn.connect("clicked", self._on_cycle_orientation)

        self.fit_btn = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Toggle Fit / Fill")
        self.fit_btn.add_css_class("overlay-icon-btn")
        self.fit_btn.connect("clicked", self._on_toggle_fit)

        self.pro_btn = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Camera Controls")
        self.pro_btn.add_css_class("overlay-icon-btn")
        self.pro_btn.connect("clicked", self._on_toggle_pro)

        for b in (
            self.flash_btn,
            self.timer_btn,
            self.grid_btn,
            self.qr_btn,
            self.gps_btn,
            self.orient_btn,
            self.fit_btn,
            self.pro_btn,
        ):
            self.top_bar.append(b)
        self.top_box.append(self.top_bar)

        self.rec_pill = Gtk.Label(label="● REC 00:00")
        self.rec_pill.add_css_class("rec-pill")
        self.rec_pill.set_halign(Gtk.Align.CENTER)
        self.rec_pill.set_visible(False)
        self.top_box.append(self.rec_pill)

        vf_overlay.add_overlay(self.top_box)

        # Bottom-of-viewfinder overlays (QR Banner + Pro Drawer + Zoom Pill)
        bottom_vf = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bottom_vf.set_valign(Gtk.Align.END)
        bottom_vf.set_halign(Gtk.Align.FILL)
        bottom_vf.set_margin_bottom(10)
        bottom_vf.set_margin_start(10)
        bottom_vf.set_margin_end(10)

        # QR Banner
        self.qr_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.qr_banner.add_css_class("qr-banner")
        self.qr_banner.set_visible(False)

        self.qr_label = Gtk.Label(label="")
        self.qr_label.add_css_class("qr-text")
        self.qr_label.set_ellipsize(3)
        self.qr_label.set_hexpand(True)
        self.qr_label.set_xalign(0.0)

        self.qr_copy_btn = Gtk.Button(label="Copy")
        self.qr_copy_btn.connect("clicked", self._on_qr_copy)
        self.qr_open_btn = Gtk.Button(label="Open Link")
        self.qr_open_btn.add_css_class("qr-open-btn")
        self.qr_open_btn.connect("clicked", self._on_qr_open)
        qr_close_btn = Gtk.Button(icon_name="window-close-symbolic")
        qr_close_btn.connect("clicked", lambda *_: self.qr_banner.set_visible(False))

        self.qr_banner.append(self.qr_label)
        self.qr_banner.append(self.qr_copy_btn)
        self.qr_banner.append(self.qr_open_btn)
        self.qr_banner.append(qr_close_btn)
        bottom_vf.append(self.qr_banner)

        # Pro / Settings Drawer wrapped in sticky drag-handle header + ScrolledWindow
        self.pro_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.pro_container.add_css_class("pro-panel")

        self.pro_drag_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.pro_drag_area.add_css_class("pro-drag-area")
        self.pro_drag_area.set_hexpand(True)
        drag_handle = Gtk.Box()
        drag_handle.add_css_class("pro-drag-handle")
        drag_handle.set_halign(Gtk.Align.CENTER)
        drag_handle.set_valign(Gtk.Align.CENTER)
        self.pro_drag_area.append(drag_handle)
        self.pro_container.append(self.pro_drag_area)

        self.pro_scroll = Gtk.ScrolledWindow()
        self.pro_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.pro_scroll.set_propagate_natural_height(True)
        self.pro_scroll.set_max_content_height(340)
        self.pro_scroll.set_child(self._build_pro_panel())
        self.pro_container.append(self.pro_scroll)

        self._pro_handle_dismissed = False
        self._pro_drag_at_top = True
        self._pro_drag_dismissed = False
        self._pro_drag_on_scale = False
        self._attach_pro_swipe_gestures()

        self.pro_revealer = Gtk.Revealer()
        self.pro_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.pro_revealer.set_child(self.pro_container)
        bottom_vf.append(self.pro_revealer)

        # Zoom Pill
        self.zoom_btn = Gtk.Button(label="1.0×")
        self.zoom_btn.add_css_class("zoom-pill")
        self.zoom_btn.set_halign(Gtk.Align.CENTER)
        self.zoom_btn.connect("clicked", self._on_cycle_zoom)
        bottom_vf.append(self.zoom_btn)

        vf_overlay.add_overlay(bottom_vf)
        self.root_box.append(vf_overlay)

        # Control Deck (bottom in portrait, right rail in landscape)
        self.deck = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.deck.add_css_class("bottom-deck")

        self.mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mode_box.set_halign(Gtk.Align.CENTER)
        self.photo_mode_btn = Gtk.Button(label="Photo")
        self.photo_mode_btn.add_css_class("mode-pill")
        self.photo_mode_btn.add_css_class("mode-active")
        self.photo_mode_btn.connect("clicked", lambda *_: self._set_mode("photo"))

        self.video_mode_btn = Gtk.Button(label="Video")
        self.video_mode_btn.add_css_class("mode-pill")
        self.video_mode_btn.connect("clicked", lambda *_: self._set_mode("video"))

        self.qr_mode_btn = Gtk.Button(label="QR")
        self.qr_mode_btn.add_css_class("mode-pill")
        self.qr_mode_btn.connect("clicked", lambda *_: self._set_mode("qr"))

        self.mode_box.append(self.photo_mode_btn)
        self.mode_box.append(self.video_mode_btn)
        self.mode_box.append(self.qr_mode_btn)
        self.deck.append(self.mode_box)

        # Shutter row/column: [Thumbnail/Gallery] [Shutter] [Switch Camera]
        self.action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        self.action_row.set_halign(Gtk.Align.CENTER)
        self.action_row.set_valign(Gtk.Align.CENTER)

        self.thumb_btn = Gtk.Button(tooltip_text="Open Gallery")
        self.thumb_btn.add_css_class("deck-side-btn")
        self.thumb_img = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        self.thumb_img.set_pixel_size(28)
        self.thumb_btn.set_child(self.thumb_img)
        self.thumb_btn.connect("clicked", self._on_open_gallery)

        self.shutter_btn = Gtk.Button(tooltip_text="Capture")
        self.shutter_btn.add_css_class("shutter-outer")
        self.shutter_inner = Gtk.Box()
        self.shutter_inner.add_css_class("shutter-inner-photo")
        self.shutter_inner.set_halign(Gtk.Align.CENTER)
        self.shutter_inner.set_valign(Gtk.Align.CENTER)
        self.shutter_btn.set_child(self.shutter_inner)
        self.shutter_btn.connect("clicked", self._on_shutter_clicked)

        self.switch_btn = Gtk.Button(tooltip_text="Switch Camera")
        self.switch_btn.add_css_class("deck-side-btn")
        switch_icon = Gtk.Image.new_from_icon_name("camera-switch-symbolic")
        if not theme.has_icon("camera-switch-symbolic"):
            switch_icon = Gtk.Image.new_from_icon_name("object-flip-horizontal-symbolic")
        switch_icon.set_pixel_size(24)
        self.switch_btn.set_child(switch_icon)
        self.switch_btn.connect("clicked", self._on_switch_camera)

        self.action_row.append(self.thumb_btn)
        self.action_row.append(self.shutter_btn)
        self.action_row.append(self.switch_btn)
        self.deck.append(self.action_row)

        self.root_box.append(self.deck)

    def _build_pro_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.add_css_class("pro-panel-content")

        # Resolution dropdown
        res_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        res_row.append(Gtk.Label(label="Resolution", xalign=0, hexpand=True))
        self.res_model = Gtk.StringList()
        self.res_dropdown = Gtk.DropDown(model=self.res_model)
        self.res_dropdown.connect("notify::selected", self._on_resolution_changed)
        res_row.append(self.res_dropdown)
        panel.append(res_row)

        # Orientation / Rotation dropdown
        rot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rot_row.append(Gtk.Label(label="Orientation", xalign=0, hexpand=True))
        self._rotation_choices = [
            ("Auto", "auto"),
            ("Portrait", "portrait"),
            ("Landscape", "landscape-left"),
            ("Landscape (180°)", "landscape-right"),
        ]
        rot_model = Gtk.StringList.new([label for label, _ in self._rotation_choices])
        self.rot_dropdown = Gtk.DropDown(model=rot_model)
        self.rot_dropdown.set_selected(0)
        self.rot_dropdown.connect("notify::selected", self._on_rotation_changed)
        rot_row.append(self.rot_dropdown)
        panel.append(rot_row)

        # White Balance preset dropdown
        wb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        wb_row.append(Gtk.Label(label="White Bal", xalign=0, hexpand=True))
        self._wb_choices = [(key, label) for key, label, _g, _h in WB_PRESET_CHOICES]
        wb_model = Gtk.StringList.new([label for _k, label in self._wb_choices])
        self.wb_dropdown = Gtk.DropDown(model=wb_model)
        self.wb_dropdown.set_selected(0)
        self.wb_dropdown.connect("notify::selected", self._on_wb_changed)
        wb_row.append(self.wb_dropdown)
        panel.append(wb_row)

        # Exposure Mode + EV Compensation slider
        self.exp_mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.exp_mode_row.append(Gtk.Label(label="Exp Mode", xalign=0, hexpand=True))
        self._exp_modes = [("auto", "Auto"), ("manual", "Manual")]
        exp_model = Gtk.StringList.new([label for _k, label in self._exp_modes])
        self.exp_mode_dropdown = Gtk.DropDown(model=exp_model)
        self.exp_mode_dropdown.set_selected(0)
        self.exp_mode_dropdown.connect("notify::selected", self._on_exp_mode_changed)
        self.exp_mode_row.append(self.exp_mode_dropdown)
        panel.append(self.exp_mode_row)

        self.ev_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.ev_row.append(Gtk.Label(label="Exposure", width_chars=9, xalign=0))
        self.ev_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -2.0, 2.0, 0.25)
        self.ev_scale.set_value(0.0)
        self.ev_scale.set_hexpand(True)
        self.ev_scale.connect("value-changed", self._on_ev_changed)
        self.ev_val_label = Gtk.Label(label="0.0 EV", width_chars=7, xalign=1)
        self.ev_row.append(self.ev_scale)
        self.ev_row.append(self.ev_val_label)
        panel.append(self.ev_row)

        # Manual Exposure sub-controls (visible in Manual exposure mode on rear camera)
        self.manual_exp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.manual_exp_box.set_visible(False)

        shutter_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        shutter_row.append(Gtk.Label(label="Shutter", xalign=0, hexpand=True))
        shutter_model = Gtk.StringList.new([label for label, _us in REAR_SHUTTER_CHOICES])
        self.shutter_dropdown = Gtk.DropDown(model=shutter_model)
        self.shutter_dropdown.set_selected(4)  # 1/60s default
        self.shutter_dropdown.connect("notify::selected", self._on_manual_exp_changed)
        shutter_row.append(self.shutter_dropdown)
        self.manual_exp_box.append(shutter_row)

        iso_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        iso_row.append(Gtk.Label(label="ISO", width_chars=9, xalign=0))
        self.iso_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 100, 1600, 100)
        self.iso_scale.set_value(200)
        self.iso_scale.set_hexpand(True)
        self.iso_scale.connect("value-changed", self._on_manual_exp_changed)
        self.iso_val_label = Gtk.Label(label="200", width_chars=5, xalign=1)
        iso_row.append(self.iso_scale)
        iso_row.append(self.iso_val_label)
        self.manual_exp_box.append(iso_row)
        panel.append(self.manual_exp_box)

        # Focus Mode selector (Auto / Macro Close-Up / Documents)
        self.focus_mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.focus_mode_row.append(Gtk.Label(label="Close-up", xalign=0, hexpand=True))
        self._focus_mode_choices = list(FOCUS_MODE_CHOICES)
        fm_model = Gtk.StringList.new([label for _k, label in self._focus_mode_choices])
        self.focus_mode_dropdown = Gtk.DropDown(model=fm_model)
        self.focus_mode_dropdown.set_selected(0)
        self.focus_mode_dropdown.connect("notify::selected", self._on_focus_mode_changed)
        self.focus_mode_row.append(self.focus_mode_dropdown)
        panel.append(self.focus_mode_row)

        # Manual Focus slider (for rear dw9714 lens)
        self.focus_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.focus_row.append(Gtk.Label(label="Focus", width_chars=9, xalign=0))
        self.focus_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1023, 8)
        self.focus_scale.set_value(0)
        self.focus_scale.set_hexpand(True)
        self.focus_scale.connect("value-changed", self._on_focus_slider_changed)
        self.af_btn = Gtk.Button(label="AF")
        self.af_btn.connect("clicked", lambda *_: self._trigger_autofocus((0.5, 0.5)))
        self.focus_row.append(self.focus_scale)
        self.focus_row.append(self.af_btn)
        panel.append(self.focus_row)

        # Toggles row (Mic, Shutter Sound, Mirror Front, GPS Tag)
        toggles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toggles.set_halign(Gtk.Align.CENTER)

        self.mic_check = Gtk.CheckButton(label="Mic", active=True)
        self.mic_check.connect("toggled", lambda w: setattr(self, "mic_enabled", w.get_active()))

        self.sound_check = Gtk.CheckButton(label="Sound", active=True)
        self.sound_check.connect("toggled", lambda w: setattr(self, "shutter_sound_enabled", w.get_active()))

        self.mirror_check = Gtk.CheckButton(label="Mirror", active=False)
        self.mirror_check.connect("toggled", lambda w: setattr(self, "mirror_saved_front", w.get_active()))

        self.gps_check = Gtk.CheckButton(label="GPS", active=True)
        self.gps_check.connect("toggled", self._on_gps_check_toggled)

        toggles.append(self.mic_check)
        toggles.append(self.sound_check)
        toggles.append(self.mirror_check)
        toggles.append(self.gps_check)
        panel.append(toggles)

        qr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        qr_row.set_halign(Gtk.Align.CENTER)
        self.calib_check = Gtk.CheckButton(label="Color Calib", active=True)
        self.calib_check.set_tooltip_text("Apply ColorChecker calibration matrix (IMX258 rear / OV8858 front)")
        self.calib_check.connect("toggled", self._on_calib_toggled)
        self.qr_auto_open_check = Gtk.CheckButton(label="Auto-open QR", active=True)
        self.qr_auto_open_check.connect("toggled", lambda w: setattr(self, "qr_auto_open", w.get_active()))
        qr_row.append(self.calib_check)
        qr_row.append(self.qr_auto_open_check)
        panel.append(qr_row)

        storage_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        storage_row.append(Gtk.Label(label="Storage", xalign=0, hexpand=True))
        storage_model = Gtk.StringList.new(["Internal", "SD Card"])
        self.storage_dropdown = Gtk.DropDown(model=storage_model)
        self.storage_dropdown.set_selected(
            1 if self.storage_location == "sd" and is_sd_card_available() else 0
        )
        self.storage_dropdown.connect("notify::selected", self._on_storage_changed)
        storage_row.append(self.storage_dropdown)
        panel.append(storage_row)

        return panel

    def _sync_initial_layout(self) -> bool:
        w = self.get_width()
        h = self.get_height()
        if w <= 0 or h <= 0:
            disp = Gdk.Display.get_default()
            mons = disp.get_monitors() if disp else None
            if mons and mons.get_n_items() > 0:
                g = mons.get_item(0).get_geometry()
                w, h = g.width, g.height
            else:
                w, h = 360, 680
        self._apply_layout_orientation(w > h)
        return False

    def _on_viewport_resize(self, _area: Gtk.DrawingArea, _w: int, _h: int) -> None:
        win_w = self.get_width()
        win_h = self.get_height()
        if win_w > 0 and win_h > 0:
            self._apply_layout_orientation(win_w > win_h)

    def _apply_layout_orientation(self, is_landscape: bool) -> None:
        if self._is_landscape == is_landscape:
            return
        self._is_landscape = is_landscape

        if is_landscape:
            self.root_box.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.top_box.set_halign(Gtk.Align.START)
            self.top_box.set_valign(Gtk.Align.CENTER)
            self.top_box.set_margin_top(6)
            self.top_box.set_margin_start(8)
            self.top_box.set_margin_end(6)

            self.top_bar.set_orientation(Gtk.Orientation.VERTICAL)
            self.top_bar.add_css_class("top-bar-pill-vertical")

            self.deck.remove_css_class("bottom-deck")
            self.deck.add_css_class("side-deck")
            self.deck.set_valign(Gtk.Align.FILL)

            self.mode_box.set_orientation(Gtk.Orientation.VERTICAL)
            self.mode_box.set_spacing(4)

            self.action_row.set_orientation(Gtk.Orientation.VERTICAL)
            self.action_row.set_spacing(12)
            self.action_row.set_vexpand(True)

            self.pro_scroll.set_max_content_height(190)
        else:
            self.root_box.set_orientation(Gtk.Orientation.VERTICAL)
            self.top_box.set_halign(Gtk.Align.FILL)
            self.top_box.set_valign(Gtk.Align.START)
            self.top_box.set_margin_top(10)
            self.top_box.set_margin_start(10)
            self.top_box.set_margin_end(10)

            self.top_bar.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.top_bar.remove_css_class("top-bar-pill-vertical")

            self.deck.remove_css_class("side-deck")
            self.deck.add_css_class("bottom-deck")
            self.deck.set_valign(Gtk.Align.END)

            self.mode_box.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.mode_box.set_spacing(8)

            self.action_row.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.action_row.set_spacing(20)
            self.action_row.set_vexpand(False)

            self.pro_scroll.set_max_content_height(340)

        # If window entered landscape in auto mode while sensor still reports normal, align camera to landscape
        self._maybe_update_auto_camera_orientation()

    def _effective_auto_device_orientation(self) -> str:
        sensor_orient = self.orient_monitor.refresh()
        if sensor_orient in ("left-up", "right-up", "bottom-up"):
            return sensor_orient
        if self._is_landscape:
            return "left-up"
        return "normal"

    def _maybe_update_auto_camera_orientation(self) -> None:
        if (
            self.pipeline.rotation_override != "auto"
            or self.pipeline.is_recording
            or not self.cameras
            or not self.pipeline.camera
        ):
            return
        target_orient = self._effective_auto_device_orientation()
        cur_flip = self.pipeline.get_effective_flip_method()
        new_flip = self.pipeline.get_effective_flip_method(device_orientation=target_orient)
        self.pipeline.device_orientation = target_orient
        if cur_flip != new_flip:
            self.pipeline.start_preview_async(
                self.pipeline.camera,
                device_orientation=target_orient,
            )

    def _on_sensor_orientation_changed(self, new_orient: str) -> None:
        GLib.idle_add(self._handle_sensor_orientation_ui, new_orient)

    def _handle_sensor_orientation_ui(self, _new_orient: str) -> bool:
        self._maybe_update_auto_camera_orientation()
        return False

    def _setup_shortcuts(self) -> None:
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, _state) -> bool:
        if keyval in (Gdk.KEY_space, Gdk.KEY_Return, Gdk.KEY_AudioRaiseVolume, Gdk.KEY_AudioLowerVolume):
            self._on_shutter_clicked()
            return True
        if keyval in (Gdk.KEY_c, Gdk.KEY_C):
            self._on_switch_camera()
            return True
        if keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self._on_cycle_flash()
            return True
        if keyval in (Gdk.KEY_o, Gdk.KEY_O):
            self._on_cycle_orientation()
            return True
        return False

    def _activate_camera(self, index: int) -> None:
        if not self.cameras:
            return
        self.camera_index = index % len(self.cameras)
        cam = self.cameras[self.camera_index]

        if self.flash_mode == "torch":
            self.flash.set_torch(False)
            self.flash_mode = "off"
            self._update_flash_button()

        self.focus.bind_for_camera(cam)
        if self.focus.available:
            step = max(1, (self.focus.max_val - self.focus.min_val) // 128)
            self._suppress_focus_signal = True
            self.focus_scale.set_range(self.focus.min_val, self.focus.max_val)
            self.focus_scale.set_increments(step, step * 4)
            cur_focus = self.focus.get_focus()
            self.focus_scale.set_value(
                cur_focus if cur_focus is not None else self.focus.default_val
            )
            self._suppress_focus_signal = False

        self.flash_btn.set_sensitive(cam.has_flash)
        self.focus_mode_row.set_visible(cam.has_focus and self.focus.available)
        self.focus_row.set_visible(cam.has_focus and self.focus.available)
        self.exp_mode_row.set_visible(cam.facing == "rear")
        is_manual_rear = cam.facing == "rear" and self.rear_ctrl.exposure_mode == "manual"
        self.manual_exp_box.set_visible(is_manual_rear)
        self.ev_row.set_visible(not is_manual_rear)
        self.calib_check.set_sensitive(True)
        self.switch_btn.set_sensitive(len(self.cameras) > 1)

        self._suppress_res_signal = True
        while self.res_model.get_n_items() > 0:
            self.res_model.remove(0)
        selected_idx = 0
        for i, r in enumerate(cam.supported_resolutions):
            self.res_model.append(resolution_label(r))
            if r == cam.default_resolution:
                selected_idx = i
        self.res_dropdown.set_selected(selected_idx)
        self._suppress_res_signal = False

        if self._active_paintable and self._paintable_inv_handler_id is not None:
            try:
                self._active_paintable.disconnect(self._paintable_inv_handler_id)
            except Exception:
                pass
            self._paintable_inv_handler_id = None
            self._active_paintable = None
        self.picture.set_paintable(None)

        if cam.facing == "front":
            self.front_ae.reset()

        self.pipeline.set_zoom(1.0)
        self.zoom_btn.set_label("1.0×")
        self._watchdog_recoveries = 0
        self.pipeline.start_preview_async(
            cam,
            resolution=cam.default_resolution,
            device_orientation=self._effective_auto_device_orientation(),
        )

    def _on_pipeline_stream_active(self, cam: CameraInfo) -> None:
        if self._cleaned_up:
            return
        time.sleep(0.30)
        if self._cleaned_up or not self.pipeline.camera:
            return
        if cam.facing == "front" and self.pipeline.camera.facing == "front":
            self.front_ae.apply(cam)
        elif cam.facing == "rear" and self.pipeline.camera.facing == "rear":
            self.rear_ctrl.apply(cam)

    def _poll_front_ae(self) -> bool:
        if (
            self._cleaned_up
            or self._viewfinder_paused
            or self._capture_busy
            or self.pipeline.is_recording
            or not self.cameras
        ):
            return True
        cam = self.cameras[self.camera_index]
        if cam.facing != "front":
            return True
        frame = self.pipeline.get_latest_frame_now()
        if not frame:
            return True
        rgb_bytes, _w, _h, _ts = frame
        if not rgb_bytes:
            return True
        mean_luma = float(np.frombuffer(rgb_bytes, dtype=np.uint8)[::64].mean())
        ev_bias = self.pipeline.exposure_ev

        def _adjust() -> None:
            self.front_ae.step_from_luma(cam, mean_luma, ev_bias=ev_bias)

        threading.Thread(target=_adjust, daemon=True).start()
        return True

    def _on_pipeline_paintable(self, paintable: object) -> None:
        def _bind() -> bool:
            if self._active_paintable and self._paintable_inv_handler_id is not None:
                try:
                    self._active_paintable.disconnect(self._paintable_inv_handler_id)
                except Exception:
                    pass
                self._paintable_inv_handler_id = None
            self._active_paintable = paintable
            if paintable is not None:
                self._paintable_inv_handler_id = paintable.connect(
                    "invalidate-contents",
                    lambda *_: self.pipeline.notify_frame_rendered(),
                )
            self.picture.set_paintable(paintable)
            return False

        GLib.idle_add(_bind)

    def _on_pipeline_error(self, message: str) -> None:
        GLib.idle_add(self._show_toast, f"Camera error: {message}")

    def _check_preview_health(self) -> bool:
        if (
            self._viewfinder_paused
            or not self.cameras
            or not self.pipeline.camera
            or self.pipeline.is_recording
            or self._capture_busy
        ):
            return True
        now = time.monotonic()
        if (
            now - self.pipeline._preview_started_at > 4.5
            and now - self.pipeline._last_frame_monotonic > 4.5
            and self._watchdog_recoveries < 3
        ):
            self._watchdog_recoveries += 1
            self.pipeline.start_preview_async(
                self.pipeline.camera,
                device_orientation=self._effective_auto_device_orientation(),
            )
        elif now - self.pipeline._last_frame_monotonic < 2.0:
            self._watchdog_recoveries = 0
        return True

    def _show_toast(self, text: str) -> None:
        toast = Adw.Toast.new(text)
        toast.set_timeout(2)
        self.toast_overlay.add_toast(toast)

    def _on_switch_camera(self, *_args) -> None:
        if self.pipeline.is_recording or self._countdown_active or len(self.cameras) < 2:
            return
        next_idx = (self.camera_index + 1) % len(self.cameras)
        self._activate_camera(next_idx)
        self._show_toast(self.cameras[next_idx].label)

    def _on_resolution_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_res_signal or self.pipeline.is_recording or not self.cameras:
            return
        cam = self.cameras[self.camera_index]
        idx = dropdown.get_selected()
        if 0 <= idx < len(cam.supported_resolutions):
            res = cam.supported_resolutions[idx]
            self._viewfinder_paused = False

            def _done(err: Optional[Exception]) -> None:
                if err:
                    GLib.idle_add(self._show_toast, f"Resolution failed: {err}")
                else:
                    GLib.idle_add(self._show_toast, f"Still resolution: {resolution_label(res)}")

            self.pipeline.set_still_resolution_async(cam, res, on_done=_done)

    def _set_orientation_choice(self, idx: int, show_toast: bool = False) -> None:
        if self.pipeline.is_recording or not self.cameras:
            return
        idx = idx % len(self._rotation_choices)
        label, mode_val = self._rotation_choices[idx]

        self._suppress_rot_signal = True
        self.rot_dropdown.set_selected(idx)
        self._suppress_rot_signal = False

        if mode_val == "auto":
            self.orient_btn.remove_css_class("active-toggle")
        else:
            self.orient_btn.add_css_class("active-toggle")
        self.orient_btn.set_tooltip_text(f"Orientation: {label}")

        cam = self.cameras[self.camera_index]
        self.pipeline.start_preview_async(
            cam,
            rotation_override=mode_val,
            device_orientation=self._effective_auto_device_orientation(),
        )
        if show_toast:
            self._show_toast(f"Orientation: {label}")

    def _on_rotation_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_rot_signal or self.pipeline.is_recording or not self.cameras:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._rotation_choices):
            self._set_orientation_choice(idx, show_toast=False)

    def _on_cycle_orientation(self, *_args) -> None:
        if self.pipeline.is_recording or not self.cameras:
            return
        cur = self.rot_dropdown.get_selected()
        self._set_orientation_choice((cur + 1) % len(self._rotation_choices), show_toast=True)

    def _push_rear_controls_async(self) -> None:
        if not self.cameras:
            return
        cam = self.cameras[self.camera_index]
        if cam.facing != "rear":
            return
        threading.Thread(target=self.rear_ctrl.apply, args=(cam,), daemon=True).start()

    def _on_wb_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_wb_signal:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._wb_choices):
            key, label = self._wb_choices[idx]
            self.pipeline.set_white_balance(key)
            self.rear_ctrl.set_white_balance(key)
            self._push_rear_controls_async()
            self._show_toast(f"White Balance: {label}")

    def _on_exp_mode_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_exp_signal or not self.cameras:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._exp_modes):
            mode_key, _label = self._exp_modes[idx]
            cam = self.cameras[self.camera_index]
            is_manual = mode_key == "manual" and cam.facing == "rear"
            self.manual_exp_box.set_visible(is_manual)
            self.ev_row.set_visible(not is_manual)
            if is_manual:
                self.pipeline.set_exposure_ev(0.0)
                sh_idx = self.shutter_dropdown.get_selected()
                exp_us = REAR_SHUTTER_CHOICES[sh_idx][1] if 0 <= sh_idx < len(REAR_SHUTTER_CHOICES) else 16667
                gain = max(1.0, float(self.iso_scale.get_value()) / 100.0)
                self.rear_ctrl.set_exposure(mode="manual", exposure_us=exp_us, gain=gain)
                self._show_toast("Exposure: Manual")
            else:
                self.pipeline.set_exposure_ev(self.ev_scale.get_value())
                self.rear_ctrl.set_exposure(mode="auto")
                self._show_toast("Exposure: Auto")
            self._push_rear_controls_async()

    def _on_ev_changed(self, scale: Gtk.Scale) -> None:
        ev = float(scale.get_value())
        self.ev_val_label.set_text(f"{ev:+.1f} EV" if abs(ev) > 1e-2 else "0.0 EV")
        self.pipeline.set_exposure_ev(ev)

    def _on_manual_exp_changed(self, *_args) -> None:
        if self._suppress_exp_signal or self.rear_ctrl.exposure_mode != "manual":
            return
        sh_idx = self.shutter_dropdown.get_selected()
        exp_us = REAR_SHUTTER_CHOICES[sh_idx][1] if 0 <= sh_idx < len(REAR_SHUTTER_CHOICES) else 16667
        iso_val = int(round(self.iso_scale.get_value()))
        self.iso_val_label.set_text(str(iso_val))
        self.rear_ctrl.set_exposure(mode="manual", exposure_us=exp_us, gain=iso_val / 100.0)
        self._push_rear_controls_async()

    def _on_focus_mode_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_focus_mode_signal or not self.cameras:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._focus_mode_choices):
            key, label = self._focus_mode_choices[idx]
            self.pipeline.set_focus_mode(key)
            preset = FOCUS_MODE_PRESETS.get(key, FOCUS_MODE_PRESETS["auto"])
            span_scale = max(1.0, float(self.focus.max_val - self.focus.min_val) / 1023.0)
            init_pos = max(
                self.focus.min_val,
                min(self.focus.max_val, int(round(int(preset["init_pos"]) * span_scale))),
            )
            self._suppress_focus_signal = True
            self.focus_scale.set_value(init_pos)
            self._suppress_focus_signal = False
            threading.Thread(target=self.focus.set_focus, args=(init_pos,), daemon=True).start()
            self._show_toast(f"Focus: {label}")
            self._trigger_autofocus((0.5, 0.5))

    def _on_calib_toggled(self, check: Gtk.CheckButton) -> None:
        self.pipeline.set_color_calibration(check.get_active())

    def _on_focus_slider_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_focus_signal:
            return
        val = int(scale.get_value())
        threading.Thread(target=self.focus.set_focus, args=(val,), daemon=True).start()

    def _on_cycle_flash(self, *_args) -> None:
        cam = self.cameras[self.camera_index] if self.cameras else None
        if not cam or not cam.has_flash:
            return
        order = ["off", "on", "torch"]
        self.flash_mode = order[(order.index(self.flash_mode) + 1) % len(order)]
        self.flash.set_torch(self.flash_mode == "torch")
        self._update_flash_button()

    def _update_flash_button(self) -> None:
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        has_flash_on_icon = theme.has_icon("flash-on-symbolic")
        if self.flash_mode == "off":
            self.flash_btn.remove_css_class("active-toggle")
            self.flash_btn.set_tooltip_text("Flash: Off")
            self.flash_btn.set_icon_name("flash-off-symbolic" if has_flash_on_icon else "weather-clear-night-symbolic")
        elif self.flash_mode == "on":
            self.flash_btn.add_css_class("active-toggle")
            self.flash_btn.set_tooltip_text("Flash: On (Capture)")
            self.flash_btn.set_icon_name("flash-on-symbolic" if has_flash_on_icon else "weather-clear-symbolic")
        else:
            self.flash_btn.add_css_class("active-toggle")
            self.flash_btn.set_tooltip_text("Flash: Torch")
            self.flash_btn.set_icon_name("torch-symbolic" if theme.has_icon("torch-symbolic") else "weather-clear-symbolic")

    def _on_cycle_timer(self, *_args) -> None:
        order = [0, 3, 5, 10]
        self.timer_seconds = order[(order.index(self.timer_seconds) + 1) % len(order)]
        if self.timer_seconds == 0:
            self.timer_btn.set_label("⏱")
            self.timer_btn.remove_css_class("active-toggle")
            self.timer_btn.set_tooltip_text("Self-Timer: Off")
        else:
            self.timer_btn.set_label(f"{self.timer_seconds}s")
            self.timer_btn.add_css_class("active-toggle")
            self.timer_btn.set_tooltip_text(f"Self-Timer: {self.timer_seconds}s")

    def _on_cycle_grid(self, *_args) -> None:
        order = ["off", "thirds", "cross"]
        self.grid_mode = order[(order.index(self.grid_mode) + 1) % len(order)]
        if self.grid_mode == "off":
            self.grid_btn.remove_css_class("active-toggle")
        else:
            self.grid_btn.add_css_class("active-toggle")
        self.grid_btn.set_tooltip_text(f"Grid: {self.grid_mode.title()}")
        self.grid_area.queue_draw()

    def _on_toggle_qr(self, *_args) -> None:
        self.qr_enabled = not self.qr_enabled
        if self.qr_enabled:
            self.qr_btn.add_css_class("active-toggle")
            self.qr_btn.set_tooltip_text("QR Scanner: On")
        else:
            self.qr_btn.remove_css_class("active-toggle")
            self.qr_btn.set_tooltip_text("QR Scanner: Off")
            self.qr_banner.set_visible(False)

    def _on_toggle_gps(self, *_args) -> None:
        self._set_gps_enabled(not self.gps_enabled, show_toast=True)

    def _on_gps_check_toggled(self, check: Gtk.CheckButton) -> None:
        if self._suppress_gps_signal:
            return
        self._set_gps_enabled(check.get_active(), show_toast=False)

    def _set_gps_enabled(self, enabled: bool, show_toast: bool = False) -> None:
        self.gps_enabled = enabled
        self._suppress_gps_signal = True
        self.gps_check.set_active(enabled)
        self._suppress_gps_signal = False
        if enabled:
            self.location.start()
            if show_toast:
                fix = self.location.get_fix()
                if fix:
                    self._show_toast(f"GPS Fix: {fix.format_coords()}")
                else:
                    self._show_toast("GPS Geo-tag: Searching…")
        else:
            self.location.stop()
            if show_toast:
                self._show_toast("GPS Geo-tag: Off")

    def _on_gps_status_changed(self, status: str, fix: Optional[GPSFix]) -> None:
        GLib.idle_add(self._update_gps_ui, status, fix)

    def _update_gps_ui(self, status: str, fix: Optional[GPSFix]) -> bool:
        self.gps_btn.remove_css_class("active-toggle")
        self.gps_btn.remove_css_class("gps-fix")
        if status == "searching":
            self.gps_btn.add_css_class("active-toggle")
            self.gps_btn.set_tooltip_text("GPS: Acquiring fix…")
        elif status == "fix" and fix is not None:
            self.gps_btn.add_css_class("gps-fix")
            self.gps_btn.set_tooltip_text(f"GPS Fix: {fix.format_coords()}")
        elif status == "error":
            self.gps_btn.set_tooltip_text("GPS unavailable")
        else:
            self.gps_btn.set_tooltip_text("GPS Geo-tag: Off")
        return False

    def _on_toggle_fit(self, *_args) -> None:
        self.content_fit_cover = not self.content_fit_cover
        self.picture.set_content_fit(Gtk.ContentFit.COVER if self.content_fit_cover else Gtk.ContentFit.CONTAIN)

    def _set_pro_visible(self, show: bool) -> None:
        self.pro_revealer.set_reveal_child(show)
        if show:
            self.pro_btn.add_css_class("active-toggle")
        else:
            self.pro_btn.remove_css_class("active-toggle")
            vadj = self.pro_scroll.get_vadjustment()
            if vadj is not None:
                vadj.set_value(0)

    def _on_toggle_pro(self, *_args) -> None:
        self._set_pro_visible(not self.pro_revealer.get_reveal_child())

    def _attach_pro_swipe_gestures(self) -> None:
        """Attach downward drag and swipe gestures to dismiss the settings drawer."""
        handle_drag = Gtk.GestureDrag()
        handle_drag.connect("drag-begin", self._on_pro_handle_drag_begin)
        handle_drag.connect("drag-update", self._on_pro_handle_drag_update)
        self.pro_drag_area.add_controller(handle_drag)

        handle_swipe = Gtk.GestureSwipe()
        handle_swipe.connect("swipe", self._on_pro_handle_swipe)
        self.pro_drag_area.add_controller(handle_swipe)

        scroll_drag = Gtk.GestureDrag()
        scroll_drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll_drag.connect("drag-begin", self._on_pro_scroll_drag_begin)
        scroll_drag.connect("drag-update", self._on_pro_scroll_drag_update)
        self.pro_scroll.add_controller(scroll_drag)

        scroll_swipe = Gtk.GestureSwipe()
        scroll_swipe.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll_swipe.connect("swipe", self._on_pro_scroll_swipe)
        self.pro_scroll.add_controller(scroll_swipe)

    def _is_inside_scale(self, widget: Optional[Gtk.Widget]) -> bool:
        cur = widget
        while cur is not None and cur is not self.pro_scroll:
            if isinstance(cur, Gtk.Scale):
                return True
            cur = cur.get_parent()
        return False

    def _on_pro_handle_drag_begin(self, _gesture: Gtk.GestureDrag, _start_x: float, _start_y: float) -> None:
        self._pro_handle_dismissed = False

    def _on_pro_handle_drag_update(self, gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        if (
            self.pro_revealer.get_reveal_child()
            and not self._pro_handle_dismissed
            and offset_y >= 24.0
            and offset_y > abs(offset_x) * 1.2
        ):
            self._pro_handle_dismissed = True
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._set_pro_visible(False)

    def _on_pro_handle_swipe(self, _gesture: Gtk.GestureSwipe, vx: float, vy: float) -> None:
        if self.pro_revealer.get_reveal_child() and vy > 150.0 and vy > abs(vx) * 1.2:
            self._set_pro_visible(False)

    def _on_pro_scroll_drag_begin(self, _gesture: Gtk.GestureDrag, start_x: float, start_y: float) -> None:
        self._pro_drag_dismissed = False
        vadj = self.pro_scroll.get_vadjustment()
        self._pro_drag_at_top = vadj is None or vadj.get_value() <= 1.0
        picked = self.pro_scroll.pick(start_x, start_y, Gtk.PickFlags.DEFAULT)
        self._pro_drag_on_scale = self._is_inside_scale(picked)

    def _on_pro_scroll_drag_update(self, gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        vadj = self.pro_scroll.get_vadjustment()
        at_top = vadj is None or vadj.get_value() <= 1.0
        if (
            self.pro_revealer.get_reveal_child()
            and not self._pro_drag_dismissed
            and self._pro_drag_at_top
            and not self._pro_drag_on_scale
            and at_top
            and offset_y >= 48.0
            and offset_y > abs(offset_x) * 1.4
        ):
            self._pro_drag_dismissed = True
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._set_pro_visible(False)

    def _on_pro_scroll_swipe(self, _gesture: Gtk.GestureSwipe, vx: float, vy: float) -> None:
        vadj = self.pro_scroll.get_vadjustment()
        at_top = vadj is None or vadj.get_value() <= 1.0
        if (
            self.pro_revealer.get_reveal_child()
            and self._pro_drag_at_top
            and not self._pro_drag_on_scale
            and at_top
            and vy > 280.0
            and vy > abs(vx) * 1.4
        ):
            self._set_pro_visible(False)

    def _on_cycle_zoom(self, *_args) -> None:
        steps = [1.0, 1.5, 2.0, 3.0]
        cur = self.pipeline.zoom
        nxt = steps[0]
        for s in steps:
            if s > cur + 0.1:
                nxt = s
                break
        z = self.pipeline.set_zoom(nxt)
        self.zoom_btn.set_label(f"{z:.1f}×")

    def _on_pinch_begin(self, _gesture, _seq) -> None:
        self._zoom_gesture_base = self.pipeline.zoom

    def _on_pinch_scale(self, _gesture, scale: float) -> None:
        z = self.pipeline.set_zoom(self._zoom_gesture_base * scale)
        self.zoom_btn.set_label(f"{z:.1f}×")

    def _on_viewfinder_tap(self, _gesture, _n_press: int, x: float, y: float) -> None:
        w = max(1.0, float(self.picture.get_width()))
        h = max(1.0, float(self.picture.get_height()))
        nx = max(0.05, min(0.95, x / w))
        ny = max(0.05, min(0.95, y / h))
        self._trigger_autofocus((nx, ny))

    def _trigger_autofocus(self, roi_norm: tuple[float, float]) -> None:
        cam = self.cameras[self.camera_index] if self.cameras else None
        if not cam or not cam.has_focus or not self.focus.available:
            return
        mode = self.pipeline.focus_mode
        self._focus_reticle = (roi_norm[0], roi_norm[1], time.monotonic() + 2.5, "yellow")
        self.grid_area.queue_draw()
        GLib.timeout_add(2600, lambda: self.grid_area.queue_draw() or False)

        def _run_af() -> None:
            res = self.pipeline.autofocus_sweep(roi_norm, mode=mode)
            if res is not None:
                best_pos, _score = res
                GLib.idle_add(self._on_af_done, roi_norm, best_pos, mode)

        threading.Thread(target=_run_af, daemon=True).start()

    def _on_af_done(self, roi_norm: tuple[float, float], best_pos: int, mode: str = "auto") -> None:
        self._suppress_focus_signal = True
        self.focus_scale.set_value(best_pos)
        self._suppress_focus_signal = False
        self._focus_reticle = (roi_norm[0], roi_norm[1], time.monotonic() + 0.9, "green")
        self.grid_area.queue_draw()
        GLib.timeout_add(1000, lambda: self.grid_area.queue_draw() or False)
        label = str(FOCUS_MODE_PRESETS.get(mode, FOCUS_MODE_PRESETS["auto"])["label"]).split(" ")[0]
        if mode != "auto":
            self._show_toast(f"{label} Focused ({best_pos})")

    def _draw_overlay(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        if self.grid_mode == "thirds":
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.32)
            cr.set_line_width(1.0)
            for frac in (1.0 / 3.0, 2.0 / 3.0):
                x = width * frac
                y = height * frac
                cr.move_to(x, 0)
                cr.line_to(x, height)
                cr.move_to(0, y)
                cr.line_to(width, y)
            cr.stroke()
        elif self.grid_mode == "cross":
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.42)
            cr.set_line_width(1.2)
            cx, cy = width / 2.0, height / 2.0
            cr.move_to(cx - 22, cy)
            cr.line_to(cx + 22, cy)
            cr.move_to(cx, cy - 22)
            cr.line_to(cx, cy + 22)
            cr.stroke()

        if self.mode == "qr":
            box_sz = min(width, height) * 0.56
            x0 = (width - box_sz) / 2.0
            y0 = (height - box_sz) / 2.0
            x1 = x0 + box_sz
            y1 = y0 + box_sz
            corner = max(18.0, box_sz * 0.16)
            if time.monotonic() <= self._qr_hit_until:
                cr.set_source_rgba(0.2, 0.9, 0.4, 0.95)
            else:
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.78)
            cr.set_line_width(3.0)
            for cx, cy, dx, dy in (
                (x0, y0, corner, corner),
                (x1, y0, -corner, corner),
                (x0, y1, corner, -corner),
                (x1, y1, -corner, -corner),
            ):
                cr.move_to(cx + dx, cy)
                cr.line_to(cx, cy)
                cr.line_to(cx, cy + dy)
            cr.stroke()

        if self._focus_reticle:
            nx, ny, exp, color = self._focus_reticle
            if time.monotonic() <= exp:
                if color == "green":
                    cr.set_source_rgba(0.2, 0.9, 0.4, 0.9)
                else:
                    cr.set_source_rgba(1.0, 0.84, 0.04, 0.9)
                cr.set_line_width(2.2)
                cr.arc(nx * width, ny * height, 28.0, 0, 2 * math.pi)
                cr.stroke()
            else:
                self._focus_reticle = None

    def _restart_qr_timer(self, interval_ms: int) -> None:
        if self._qr_timer_id is not None:
            try:
                GLib.source_remove(self._qr_timer_id)
            except Exception:
                pass
            self._qr_timer_id = None
        if self.cameras and not self._cleaned_up:
            self._qr_timer_id = GLib.timeout_add(interval_ms, self._poll_qr_scan)

    def _set_mode(self, mode: str) -> None:
        if self.pipeline.is_recording or self._countdown_active:
            return
        self.mode = mode
        for cls in ("shutter-inner-photo", "shutter-inner-video", "shutter-inner-qr"):
            self.shutter_inner.remove_css_class(cls)
        self.photo_mode_btn.remove_css_class("mode-active")
        self.video_mode_btn.remove_css_class("mode-active")
        self.qr_mode_btn.remove_css_class("mode-active")

        if mode == "photo":
            self.photo_mode_btn.add_css_class("mode-active")
            self.shutter_inner.add_css_class("shutter-inner-photo")
            self.shutter_btn.set_tooltip_text("Capture")
            self._restart_qr_timer(2000)
        elif mode == "video":
            self.video_mode_btn.add_css_class("mode-active")
            self.shutter_inner.add_css_class("shutter-inner-video")
            self.shutter_btn.set_tooltip_text("Record Video")
            self._restart_qr_timer(2000)
        else:
            self.qr_mode_btn.add_css_class("mode-active")
            self.shutter_inner.add_css_class("shutter-inner-qr")
            self.shutter_btn.set_tooltip_text("Scan QR Code")
            if not self.qr_enabled:
                self._on_toggle_qr()
            # Reset debounce when switching to QR mode so scanning a code works immediately
            self._last_opened_qr_url = ""
            self._last_opened_qr_time = 0.0
            self._restart_qr_timer(450)
            GLib.idle_add(lambda: (self._poll_qr_scan(), False)[1])
        self.grid_area.queue_draw()

    def _on_shutter_clicked(self, *_args) -> None:
        if not self.cameras or self._capture_busy:
            return
        if self.mode == "qr":
            if self._last_qr_url and self.qr_banner.get_visible():
                self._open_qr_url(self._last_qr_url)
            else:
                self._trigger_autofocus((0.5, 0.5))
                self._poll_qr_scan()
            return
        if self.mode == "video":
            if self.pipeline.is_recording:
                self._stop_video_recording()
            else:
                self._start_video_recording()
            return

        if self._countdown_active:
            return
        if self.timer_seconds > 0:
            self._start_countdown(self.timer_seconds)
        else:
            self._take_photo()

    def _start_countdown(self, seconds: int) -> None:
        self._countdown_active = True
        remaining = [seconds]
        self.countdown_label.set_visible(True)
        self.countdown_label.set_text(str(remaining[0]))

        def _tick() -> bool:
            remaining[0] -= 1
            if remaining[0] <= 0:
                self._countdown_timer_id = None
                self.countdown_label.set_visible(False)
                self._countdown_active = False
                self._take_photo()
                return False
            self.countdown_label.set_text(str(remaining[0]))
            return True

        self._countdown_timer_id = GLib.timeout_add(1000, _tick)

    def _on_storage_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._updating_storage_ui:
            return
        want_sd = dropdown.get_selected() == 1
        if want_sd and not is_sd_card_available():
            self._updating_storage_ui = True
            dropdown.set_selected(0)
            self._updating_storage_ui = False
            self.storage_location = "internal"
            self._config["storage"] = "internal"
            save_camera_config(self._config)
            self._show_toast("SD card not mounted at /media/sd")
            return
        self.storage_location = "sd" if want_sd else "internal"
        self._config["storage"] = self.storage_location
        save_camera_config(self._config)
        self.refresh_thumbnail()
        self._show_toast(
            "Saving photos & videos to SD card" if want_sd else "Saving to Internal storage"
        )

    def _take_photo(self) -> None:
        self._capture_busy = True
        if self.shutter_sound_enabled:
            play_shutter_sound()

        self.shutter_flash_box.set_visible(True)
        GLib.timeout_add(130, lambda: self.shutter_flash_box.set_visible(False) or False)
        if self.pipeline.resolution == "4208x3120":
            self._show_toast("Capturing 4208×3120 (13MP)…")

        flash_mode = self.flash_mode
        mirror_saved = self.mirror_saved_front
        gps_fix = self.location.get_fix() if self.gps_enabled else None
        pic_dir, _vid_dir, using_sd = resolve_media_dirs(self.storage_location)
        if self.storage_location == "sd" and not using_sd:
            self._show_toast("SD card unavailable — saving to Internal")

        def _worker() -> None:
            try:
                path = self.pipeline.capture_photo(
                    output_dir=pic_dir,
                    flash_mode=flash_mode,
                    mirror_saved_front=mirror_saved,
                    gps_fix=gps_fix,
                )
                GLib.idle_add(self._on_photo_saved, path)
            except Exception as e:
                GLib.idle_add(self._on_photo_error, str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_photo_saved(self, path: str) -> None:
        self._capture_busy = False
        self.refresh_thumbnail()
        note = f" · {self.pipeline.last_capture_note}" if self.pipeline.last_capture_note else ""
        sd_tag = " (SD)" if is_sd_card_available() and path.startswith(get_sd_mount_dir()) else ""
        self._show_toast(f"Saved {os.path.basename(path)}{sd_tag}{note}")

    def _on_photo_error(self, err: str) -> None:
        self._capture_busy = False
        self._show_toast(f"Capture failed: {err}")

    def _start_video_recording(self) -> None:
        self._inhibit_screensaver()
        self.switch_btn.set_sensitive(False)
        self.res_dropdown.set_sensitive(False)
        self.rot_dropdown.set_sensitive(False)
        self.orient_btn.set_sensitive(False)
        try:
            _pic_dir, vid_dir, using_sd = resolve_media_dirs(self.storage_location)
            if self.storage_location == "sd" and not using_sd:
                self._show_toast("SD card unavailable — saving to Internal")
            self.pipeline.start_recording(output_dir=vid_dir, with_audio=self.mic_enabled)
            self.shutter_inner.remove_css_class("shutter-inner-video")
            self.shutter_inner.add_css_class("shutter-inner-recording")
            self._rec_start_time = time.monotonic()
            self.rec_pill.set_label("● REC 00:00")
            self.rec_pill.set_visible(True)
            self._rec_timer_id = GLib.timeout_add(500, self._update_rec_timer)
        except Exception as e:
            self.switch_btn.set_sensitive(len(self.cameras) > 1)
            self.res_dropdown.set_sensitive(True)
            self.rot_dropdown.set_sensitive(True)
            self.orient_btn.set_sensitive(True)
            self._show_toast(f"Video failed: {e}")

    def _update_rec_timer(self) -> bool:
        if not self.pipeline.is_recording:
            self._rec_timer_id = None
            return False
        elapsed = int(time.monotonic() - self._rec_start_time)
        mins, secs = divmod(elapsed, 60)
        self.rec_pill.set_label(f"● REC {mins:02d}:{secs:02d}")
        return True

    def _stop_video_recording(self) -> None:
        self._capture_busy = True
        self.rec_pill.set_visible(False)
        if self._rec_timer_id is not None:
            GLib.source_remove(self._rec_timer_id)
            self._rec_timer_id = None

        def _worker() -> None:
            out_path = self.pipeline.stop_recording()
            GLib.idle_add(self._on_video_saved, out_path)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_video_saved(self, out_path: Optional[str]) -> None:
        self._capture_busy = False
        self.rec_pill.set_visible(False)
        self.shutter_inner.remove_css_class("shutter-inner-recording")
        self.shutter_inner.add_css_class("shutter-inner-video")
        self.switch_btn.set_sensitive(len(self.cameras) > 1)
        self.res_dropdown.set_sensitive(True)
        self.rot_dropdown.set_sensitive(True)
        self.orient_btn.set_sensitive(True)
        self.refresh_thumbnail()
        if out_path:
            sd_tag = (
                " (SD)"
                if is_sd_card_available() and out_path.startswith(get_sd_mount_dir())
                else ""
            )
            self._show_toast(f"Saved {os.path.basename(out_path)}{sd_tag}")

    def _poll_qr_scan(self) -> bool:
        if (
            self._cleaned_up
            or self._viewfinder_paused
            or self._capture_busy
            or self._qr_scan_busy
            or not self.qr_enabled
            or not self.qr_scanner.available
            or self.pipeline.is_recording
            or self.pipeline._af_running
        ):
            return True
        frame = self.pipeline.get_latest_frame_now()
        if not frame:
            return True

        rgb_bytes, w, h, _ = frame
        aggressive = self.mode == "qr"
        self._qr_scan_busy = True

        def _scan() -> None:
            try:
                hits = self.qr_scanner.scan_rgb_frame(rgb_bytes, w, h, aggressive=aggressive)
                if hits and not self._cleaned_up:
                    _sym_type, text = hits[0]
                    GLib.idle_add(self._show_qr_result, text)
            finally:
                self._qr_scan_busy = False

        threading.Thread(target=_scan, daemon=True).start()
        return True

    def _show_qr_result(self, text: str) -> None:
        self._last_qr_text = text
        web_url = extract_web_url(text)
        self._last_qr_url = web_url
        self.qr_label.set_text(web_url or text)
        self.qr_open_btn.set_visible(web_url is not None)
        self.qr_banner.set_visible(True)
        self._qr_hit_until = time.monotonic() + 0.8
        self.grid_area.queue_draw()
        GLib.timeout_add(850, lambda: self.grid_area.queue_draw() or False)

        now = time.monotonic()
        if (
            self.mode == "qr"
            and self.qr_auto_open
            and web_url is not None
            and (web_url != self._last_opened_qr_url or (now - self._last_opened_qr_time) >= 8.0)
        ):
            self._open_qr_url(web_url)

    def _open_qr_url(self, url: str) -> None:
        self._last_opened_qr_url = url
        self._last_opened_qr_time = time.monotonic()
        host = urllib.parse.urlsplit(url).hostname or url
        self._show_toast(f"Opening {host}…")
        try:
            launcher = Gtk.UriLauncher.new(url)
            launcher.launch(self, None, None, None)
        except Exception:
            subprocess.Popen(
                ["xdg-open", url],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _on_qr_copy(self, *_args) -> None:
        if not self._last_qr_text:
            return
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set(self._last_qr_text)
        self._show_toast("Copied QR content")

    def _on_qr_open(self, *_args) -> None:
        target = self._last_qr_url or extract_web_url(self._last_qr_text)
        if not target:
            return
        self._open_qr_url(target)

    def refresh_thumbnail(self) -> None:
        """Load the latest captured thumbnail in a background thread to keep preview smooth."""

        def _load() -> None:
            roots: list[tuple[str, tuple[str, ...]]] = [
                (PICTURES_DIR, (".jpg", ".jpeg", ".png")),
                (VIDEOS_DIR, (".mp4", ".mkv", ".webm")),
            ]
            if is_sd_card_available():
                sd_root = get_sd_mount_dir()
                roots.extend([
                    (os.path.join(sd_root, "Pictures", "Camera"), (".jpg", ".jpeg", ".png")),
                    (os.path.join(sd_root, "Videos", "Camera"), (".mp4", ".mkv", ".webm")),
                ])
            latest_pic = None
            latest_mtime = -1.0
            for folder, exts in roots:
                if os.path.isdir(folder):
                    for name in os.listdir(folder):
                        if name.lower().endswith(exts):
                            p = os.path.join(folder, name)
                            try:
                                mt = os.path.getmtime(p)
                            except OSError:
                                continue
                            if mt > latest_mtime:
                                latest_mtime = mt
                                latest_pic = p

            pix = None
            is_video = bool(latest_pic and not latest_pic.lower().endswith((".jpg", ".jpeg", ".png")))
            if latest_pic and not is_video:
                try:
                    pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(latest_pic, 44, 44, True)
                except Exception:
                    pix = None

            GLib.idle_add(self._apply_thumbnail_ui, pix, is_video)

        threading.Thread(target=_load, daemon=True).start()

    def _apply_thumbnail_ui(self, pix: Optional[GdkPixbuf.Pixbuf], is_video: bool) -> bool:
        if pix is not None:
            tex = Gdk.Texture.new_for_pixbuf(pix)
            pic = Gtk.Picture.new_for_paintable(tex)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            pic.set_size_request(44, 44)
            self.thumb_btn.set_child(pic)
        else:
            icon = Gtk.Image.new_from_icon_name(
                "video-x-generic-symbolic" if is_video else "image-x-generic-symbolic"
            )
            icon.set_pixel_size(24)
            self.thumb_btn.set_child(icon)
        return False

    def _on_open_gallery(self, *_args) -> None:
        dlg = GalleryDialog(self)
        dlg.present(self)

    def _inhibit_screensaver(self) -> None:
        """Keep the display awake and prevent screensaver lock while camera is active."""
        if self._cleaned_up:
            return
        app = self.get_application()
        if self._inhibit_cookie == 0 and app is not None and self.get_realized():
            try:
                cookie = int(
                    app.inhibit(
                        self,
                        Gtk.ApplicationInhibitFlags.IDLE,
                        "Camera viewfinder active",
                    )
                )
                if cookie > 0:
                    self._inhibit_cookie = cookie
            except Exception:
                pass
        if self._ss_cookie == 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                res = bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Inhibit",
                    GLib.Variant("(susu)", (APP_ID, 0, "Camera viewfinder active", 8)),
                    GLib.VariantType("(u)"),
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
                self._ss_cookie = int(res.unpack()[0])
            except Exception:
                try:
                    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                    res = bus.call_sync(
                        "org.freedesktop.ScreenSaver",
                        "/org/freedesktop/ScreenSaver",
                        "org.freedesktop.ScreenSaver",
                        "Inhibit",
                        GLib.Variant("(ss)", (APP_ID, "Camera viewfinder active")),
                        GLib.VariantType("(u)"),
                        Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )
                    self._ss_cookie = int(res.unpack()[0])
                except Exception:
                    self._ss_cookie = 0

    def _uninhibit_screensaver(self) -> None:
        """Release idle/screensaver inhibition."""
        if self._inhibit_cookie > 0:
            app = self.get_application()
            if app is not None:
                try:
                    app.uninhibit(self._inhibit_cookie)
                except Exception:
                    pass
            self._inhibit_cookie = 0
        if self._ss_cookie > 0:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call_sync(
                    "org.gnome.SessionManager",
                    "/org/gnome/SessionManager",
                    "org.gnome.SessionManager",
                    "Uninhibit",
                    GLib.Variant("(u)", (self._ss_cookie,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
            except Exception:
                try:
                    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                    bus.call_sync(
                        "org.freedesktop.ScreenSaver",
                        "/org/freedesktop/ScreenSaver",
                        "org.freedesktop.ScreenSaver",
                        "UnInhibit",
                        GLib.Variant("(u)", (self._ss_cookie,)),
                        None,
                        Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )
                except Exception:
                    pass
            self._ss_cookie = 0

    def _on_window_active_changed(self, *_args) -> None:
        if self._cleaned_up:
            return
        if self.props.is_active:
            self._inhibit_screensaver()
            if self._pause_timer_id is not None:
                GLib.source_remove(self._pause_timer_id)
                self._pause_timer_id = None
            if self._viewfinder_paused and self.cameras:
                self._viewfinder_paused = False
                self.pipeline.start_preview_async(
                    self.cameras[self.camera_index],
                    resolution=self.pipeline.resolution,
                    device_orientation=self._effective_auto_device_orientation(),
                )
        else:
            if self._pause_timer_id is not None:
                GLib.source_remove(self._pause_timer_id)
            self._pause_timer_id = GLib.timeout_add(3000, self._pause_if_inactive)

    def _pause_if_inactive(self) -> bool:
        self._pause_timer_id = None
        if (
            self._cleaned_up
            or self.props.is_active
            or self.pipeline.is_recording
            or self._capture_busy
            or self._countdown_active
            or self.pro_revealer.get_reveal_child()
        ):
            return False
        self._viewfinder_paused = True
        self._uninhibit_screensaver()
        if self._active_paintable and self._paintable_inv_handler_id is not None:
            try:
                self._active_paintable.disconnect(self._paintable_inv_handler_id)
            except Exception:
                pass
            self._paintable_inv_handler_id = None
            self._active_paintable = None
        self.picture.set_paintable(None)
        self.pipeline.pause_preview_async()
        return False

    def cleanup(self) -> None:
        """Stop timers, GStreamer pipeline, GPS, and hardware helpers cleanly."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._uninhibit_screensaver()

        for attr in ("_qr_timer_id", "_rec_timer_id", "_watchdog_timer_id", "_countdown_timer_id", "_pause_timer_id", "_ae_timer_id"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
                setattr(self, attr, None)

        if self._active_paintable and self._paintable_inv_handler_id is not None:
            try:
                self._active_paintable.disconnect(self._paintable_inv_handler_id)
            except Exception:
                pass
            self._paintable_inv_handler_id = None
            self._active_paintable = None
        self.picture.set_paintable(None)
        if self.pipeline.is_recording:
            self.pipeline.stop_recording()
        self.pipeline.stop()
        self.location.stop()
        self.orient_monitor.close()
        self.flash.cleanup()
        self.qr_scanner.close()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        app = self.get_application()
        if app is not None:
            GLib.idle_add(lambda: (app.quit(), False)[1])
        return False


class PineCameraApp(Adw.Application):
    """Libadwaita application wrapper for PineCamera."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def _on_unix_signal(self) -> bool:
        win = self.get_active_window()
        if win is not None:
            win.close()
        self.quit()
        return GLib.SOURCE_REMOVE

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_unix_signal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_unix_signal)
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

        css_path = os.path.join(os.path.dirname(__file__), "style.css")
        provider = Gtk.CssProvider()
        provider.load_from_path(css_path)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def do_activate(self) -> None:
        win = self.get_active_window()
        if not win:
            win = CameraWindow(self)
        win.present()

    def do_shutdown(self) -> None:
        for win in list(self.get_windows()):
            if hasattr(win, "cleanup"):
                win.cleanup()
        Adw.Application.do_shutdown(self)

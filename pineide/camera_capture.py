"""On-demand lightweight camera modal for capturing photos directly into PineIDE."""

from __future__ import annotations

import gc
import io
import json
import subprocess
import threading
import time
from typing import Callable, List, Optional

import gi
import numpy as np
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Adw, Gio, GLib, Gst, GstVideo, Gtk

Gst.init(None)


def _discover_pw_cameras() -> List[dict]:
    """Return list of {target, node_id, label, is_front, flip} dicts from pw-dump."""
    try:
        raw = subprocess.check_output(["pw-dump"], text=True, timeout=4.0)
        objs = json.loads(raw)
    except Exception:
        return []

    cams = []
    for obj in objs:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("media.class") != "Video/Source":
            continue
        node_name = str(props.get("node.name") or "")
        desc = str(props.get("node.description") or node_name)
        sensor = str(props.get("device.product.name") or props.get("node.nick") or "").lower()
        role = str(props.get("api.libcamera.location") or "").lower()
        try:
            rotation = int(props.get("api.libcamera.rotation") or 90)
        except (TypeError, ValueError):
            rotation = 90
        is_front = (
            role == "front"
            or "ov8858" in desc.lower()
            or "ov8858" in node_name.lower()
            or "imx371" in sensor
            or "front" in desc.lower()
        )
        if rotation == 90:
            flip = "vertical-flip" if is_front else "rotate-180"
        elif rotation == 270:
            flip = "horizontal-flip" if is_front else "none"
        else:
            flip = "horizontal-flip" if is_front else "none"
        base_lbl = "Front Camera" if is_front else "Rear Camera"
        lbl = f"{base_lbl} ({sensor})" if sensor else base_lbl
        cams.append(
            {
                "node_id": int(obj.get("id") or 0),
                "target": node_name or str(obj.get("id")),
                "label": lbl,
                "sensor": sensor,
                "is_front": is_front,
                "flip": flip,
            }
        )
    cams.sort(
        key=lambda c: (
            c["is_front"],
            0 if "imx376" in c["sensor"] else (1 if "imx258" in c["sensor"] else 2),
            c["node_id"],
        )
    )
    return cams


class CameraCaptureDialog(Adw.Dialog):
    """Lightweight on-demand PipeWire camera dialog delivering JPEG bytes."""

    def __init__(
        self,
        parent_win: Gtk.Window,
        on_captured: Callable[[bytes, str], None],
    ) -> None:
        super().__init__(title="Camera Input", content_width=340, content_height=500)
        self._parent_win = parent_win
        self._on_captured = on_captured
        self._cameras = _discover_pw_cameras()
        self._cam_idx = 0
        self._pipeline: Optional[Gst.Element] = None
        self._sink_elem: Optional[Gst.Element] = None
        self._active_paintable: Optional[object] = None
        self._closed = False
        self._ae_timer_id: Optional[int] = None

        self._build_ui()
        self.connect("closed", self._on_dialog_closed)

        if self._cameras:
            self._start_camera(0)
        else:
            self._status_lbl.set_text("No camera detected. Use Choose File instead.")

    def _build_ui(self) -> None:
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.close())
        hb.pack_start(cancel_btn)

        self._switch_btn = Gtk.Button(icon_name="camera-switch-symbolic", tooltip_text="Switch Camera")
        self._switch_btn.set_sensitive(len(self._cameras) > 1)
        self._switch_btn.connect("clicked", self._on_switch_camera)
        hb.pack_end(self._switch_btn)

        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=8, margin_bottom=12, margin_start=10, margin_end=10)

        self._picture = Gtk.Picture()
        self._picture.set_content_fit(Gtk.ContentFit.COVER)
        self._picture.set_can_shrink(True)
        self._picture.set_vexpand(True)
        self._picture.set_hexpand(True)

        frame = Gtk.Frame(vexpand=True)
        frame.set_child(self._picture)
        box.append(frame)

        self._status_lbl = Gtk.Label(label="Initializing camera…", xalign=0.5)
        self._status_lbl.add_css_class("dim-label")
        box.append(self._status_lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        pick_btn = Gtk.Button(label="Choose File")
        pick_btn.add_css_class("pill")
        pick_btn.connect("clicked", lambda *_: self._on_pick_image())

        self._snap_btn = Gtk.Button(label="Attach Photo")
        self._snap_btn.add_css_class("suggested-action")
        self._snap_btn.add_css_class("pill")
        self._snap_btn.set_sensitive(bool(self._cameras))
        self._snap_btn.connect("clicked", lambda *_: self._on_capture())

        btn_row.append(pick_btn)
        btn_row.append(self._snap_btn)
        box.append(btn_row)

        tv.set_content(box)
        self.set_child(tv)

    def _start_camera(self, idx: int) -> None:
        self._stop_pipeline()
        if not self._cameras:
            return
        self._cam_idx = idx % len(self._cameras)
        cam = self._cameras[self._cam_idx]
        self._status_lbl.set_text(cam["label"])

        src_caps = (
            "video/x-raw,format=RGBA,width=[1264,1280],height=[712,720]"
            if any(k in cam.get("sensor", "") for k in ("imx519", "imx376", "imx371"))
            or "cci_ac4a000" in cam.get("target", "")
            else "video/x-raw,width=1280,height=720"
        )
        pipe_str = (
            f'pipewiresrc target-object="{cam["target"]}" do-timestamp=true ! '
            f'{src_caps} ! '
            f'videoconvert ! '
            f'videoflip method={cam["flip"]} ! '
            f'videoconvert ! '
            f'gtk4paintablesink name=psink sync=false qos=false enable-last-sample=true'
        )
        try:
            pipe = Gst.parse_launch(pipe_str)
            sink = pipe.get_by_name("psink")
            if sink is None:
                raise RuntimeError("Missing gtk4paintablesink")
            paintable = sink.get_property("paintable")
            self._active_paintable = paintable
            self._picture.set_paintable(paintable)
            self._sink_elem = sink
            self._pipeline = pipe
            pipe.set_state(Gst.State.PLAYING)

            if cam["is_front"] and cam["node_id"] > 0 and ("ov8858" in cam.get("sensor", "") or not cam.get("sensor")):
                self._nudge_front_ae(cam["node_id"])
                self._ae_timer_id = GLib.timeout_add(900, lambda nid=cam["node_id"]: self._nudge_front_ae(nid))
        except Exception as exc:
            self._status_lbl.set_text(f"Camera error: {exc}")

    def _nudge_front_ae(self, node_id: int) -> bool:
        if self._closed or self._pipeline is None:
            self._ae_timer_id = None
            return False

        def worker() -> None:
            try:
                subprocess.run(
                    ["pw-cli", "set-param", str(node_id), "Props", "{ 16777217: false, exposure: 1600, gain: 3.0 }"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_switch_camera(self, *_args) -> None:
        if len(self._cameras) > 1:
            self._start_camera(self._cam_idx + 1)

    def _on_capture(self) -> None:
        sink = self._sink_elem
        if sink is None:
            return
        sample = sink.get_property("last-sample")
        if sample is None:
            self._status_lbl.set_text("Waiting for camera frame…")
            return
        caps = sample.get_caps()
        buf = sample.get_buffer()
        if not caps or not buf:
            return
        info = GstVideo.VideoInfo.new_from_caps(caps)
        if not info:
            return
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            sample = None
            buf = None
            return
        jpeg_bytes: Optional[bytes] = None
        try:
            w, h = int(info.width), int(info.height)
            fmt = info.finfo.name if info.finfo else "BGRx"
            if fmt in ("RGBx", "RGBA", "BGRx", "BGRA"):
                bpp = 4
            elif fmt in ("RGB", "BGR"):
                bpp = 3
            else:
                self._status_lbl.set_text(f"Unsupported pixel format: {fmt}")
                return

            stride = int(info.stride[0]) if info.stride else w * bpp
            arr = np.frombuffer(mapinfo.data, dtype=np.uint8)
            needed = (h - 1) * stride + w * bpp
            if arr.size < needed:
                return
            rows = arr[: h * stride].reshape((h, stride))
            pixels = rows[:, : w * bpp].reshape((h, w, bpp))
            if fmt in ("RGBx", "RGBA"):
                rgb = pixels[:, :, :3]
            elif fmt in ("BGRx", "BGRA"):
                rgb = pixels[:, :, 2::-1]
            elif fmt == "BGR":
                rgb = pixels[:, :, ::-1]
            else:
                rgb = pixels
            rgb_contig = np.ascontiguousarray(rgb)
            pil_img = Image.fromarray(rgb_contig, "RGB")
            pil_img.thumbnail((1440, 1440), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            pil_img.save(out, format="JPEG", quality=84, optimize=True)
            jpeg_bytes = out.getvalue()
        finally:
            buf.unmap(mapinfo)
            sample = None
            buf = None
            gc.collect()

        if jpeg_bytes:
            label = f"camera_{int(time.time())}.jpg"
            self.close()
            self._on_captured(jpeg_bytes, label)

    def _on_pick_image(self) -> None:
        fd = Gtk.FileDialog(title="Choose Image")
        flt = Gtk.FileFilter()
        flt.set_name("Images")
        flt.add_mime_type("image/*")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(flt)
        fd.set_filters(store)
        fd.set_default_filter(flt)

        def on_res(dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gf = dialog.open_finish(res)
            except Exception:
                return
            path = gf.get_path() if gf else None
            if not path:
                return
            try:
                with Image.open(path) as im:
                    rgb = im.convert("RGB")
                    rgb.thumbnail((1440, 1440), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    rgb.save(out, format="JPEG", quality=84, optimize=True)
                    jpeg_bytes = out.getvalue()
                self.close()
                self._on_captured(jpeg_bytes, path.rsplit("/", 1)[-1])
            except Exception as exc:
                self._status_lbl.set_text(f"Image error: {exc}")

        fd.open(self._parent_win, None, on_res)

    def _stop_pipeline(self) -> None:
        if self._ae_timer_id is not None:
            try:
                GLib.source_remove(self._ae_timer_id)
            except Exception:
                pass
            self._ae_timer_id = None
        self._picture.set_paintable(None)
        self._active_paintable = None
        self._sink_elem = None
        if self._pipeline is not None:
            try:
                self._pipeline.set_state(Gst.State.NULL)
                self._pipeline.get_state(1 * Gst.SECOND)
            except Exception:
                pass
            self._pipeline = None
        gc.collect()

    def _on_dialog_closed(self, *_args) -> None:
        self._closed = True
        self._stop_pipeline()

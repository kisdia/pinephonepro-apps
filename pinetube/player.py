"""Lightweight GStreamer playback engine with gtk4paintablesink & adaptive AV sync."""

from __future__ import annotations

import gc
import threading
from typing import Callable, Dict, Optional, Tuple

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst

from .youtube import StreamInfo

Gst.init(None)


class PineTubePlayer:
    """GStreamer player supporting muxed, split adaptive DASH, and audio-only streams."""

    def __init__(
        self,
        on_paintable: Optional[Callable[[object], None]] = None,
        on_state_changed: Optional[Callable[[str], None]] = None,
        on_buffering: Optional[Callable[[int], None]] = None,
        on_eos: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._on_paintable = on_paintable
        self._on_state_changed = on_state_changed
        self._on_buffering = on_buffering
        self._on_eos = on_eos
        self._on_error = on_error

        self._lock = threading.RLock()
        self._pipeline: Optional[Gst.Element] = None
        self._volume_elem: Optional[Gst.Element] = None
        self._sink_elem: Optional[Gst.Element] = None
        self._bus_watch_id: Optional[int] = None
        self._http_headers: Dict[str, str] = {}
        self._pending_seek_pos: float = 0.0
        self._rate: float = 1.0
        self._muted: bool = False
        self._state: str = "stopped"

    @property
    def state(self) -> str:
        return self._state

    def _emit_state(self, new_state: str) -> None:
        if self._state != new_state:
            self._state = new_state
            if self._on_state_changed:
                GLib.idle_add(lambda: (self._on_state_changed(new_state), False)[1])

    def _configure_soup_source(self, _parent, src: Gst.Element) -> None:
        try:
            if src.find_property("user-agent") is not None and "User-Agent" in self._http_headers:
                src.set_property("user-agent", self._http_headers["User-Agent"])
            if src.find_property("timeout") is not None:
                src.set_property("timeout", 15)
            if src.find_property("retries") is not None:
                src.set_property("retries", 3)
            if src.find_property("extra-headers") is not None and self._http_headers:
                st = Gst.Structure.new_empty("headers")
                for k, v in self._http_headers.items():
                    if k.lower() != "user-agent":
                        st.set_value(k, v)
                src.set_property("extra-headers", st)
        except Exception:
            pass

    def _on_decodebin_pad_added(
        self,
        _decodebin: Gst.Element,
        pad: Gst.Pad,
        target_elem: Gst.Element,
        expected_prefix: str,
    ) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or caps.is_empty():
            return
        if not (caps.to_string() or "").startswith(expected_prefix):
            return
        sink_pad = target_elem.get_static_pad("sink")
        if sink_pad and not sink_pad.is_linked():
            pad.link(sink_pad)

    def _on_bus_message(self, _bus: Gst.Bus, msg: Gst.Message) -> None:
        mtype = msg.type
        if mtype == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            txt = err.message if err else "GStreamer playback error"
            self._emit_state("stopped")
            if self._on_error:
                GLib.idle_add(lambda: (self._on_error(txt), False)[1])
        elif mtype == Gst.MessageType.EOS:
            self._emit_state("paused")
            if self._on_eos:
                GLib.idle_add(lambda: (self._on_eos(), False)[1])
        elif mtype == Gst.MessageType.BUFFERING:
            pct = int(msg.parse_buffering())
            if self._on_buffering:
                GLib.idle_add(lambda: (self._on_buffering(pct), False)[1])
        elif mtype == Gst.MessageType.ASYNC_DONE:
            if self._pending_seek_pos > 1.0:
                target = self._pending_seek_pos
                self._pending_seek_pos = 0.0
                self.seek(target)
        elif mtype == Gst.MessageType.STATE_CHANGED:
            if msg.src == self._pipeline:
                _old, new, _pending = msg.parse_state_changed()
                if new == Gst.State.PLAYING:
                    self._emit_state("playing")
                elif new == Gst.State.PAUSED:
                    self._emit_state("paused")

    def load_stream(self, stream: StreamInfo, start_pos: float = 0.0, auto_play: bool = True) -> None:
        """Build and start a GStreamer pipeline for the given StreamInfo."""
        with self._lock:
            self._stop_locked()
            self._http_headers = dict(stream.http_headers or {})
            self._pending_seek_pos = max(0.0, float(start_pos or 0.0))

            if stream.is_audio_only or not stream.audio_url:
                # Single URI mode: playbin3 handles both muxed video+audio and audio-only cleanly
                pipe = Gst.ElementFactory.make("playbin3", "pinetube-playbin")
                if pipe is None:
                    raise RuntimeError("GStreamer playbin3 plugin not available")

                pipe.set_property("uri", stream.video_url)
                pipe.set_property("mute", self._muted)
                pipe.connect("source-setup", self._configure_soup_source)

                audio_sink = Gst.ElementFactory.make("autoaudiosink", "pt-audiosink")
                if audio_sink is not None:
                    pipe.set_property("audio-sink", audio_sink)

                if stream.is_audio_only:
                    fake = Gst.ElementFactory.make("fakesink", "pt-fakesink")
                    if fake is not None:
                        pipe.set_property("video-sink", fake)
                    self._sink_elem = None
                    if self._on_paintable:
                        GLib.idle_add(lambda: (self._on_paintable(None), False)[1])
                else:
                    sink = Gst.ElementFactory.make("gtk4paintablesink", "pt-videosink")
                    if sink is None:
                        raise RuntimeError("GStreamer gtk4paintablesink plugin not available")
                    pipe.set_property("video-sink", sink)
                    self._sink_elem = sink
                    paintable = sink.get_property("paintable")
                    if self._on_paintable:
                        GLib.idle_add(lambda p=paintable: (self._on_paintable(p), False)[1])

                self._pipeline = pipe
                self._volume_elem = pipe
            else:
                # Split adaptive video + audio DASH streams sharing one GstPipeline clock
                pipe = Gst.Pipeline.new("pinetube-adaptive")

                v_dec = Gst.ElementFactory.make("uridecodebin3", "pt-vdec")
                v_q = Gst.ElementFactory.make("queue", "pt-vq")
                v_conv = Gst.ElementFactory.make("videoconvert", "pt-vconv")
                v_sink = Gst.ElementFactory.make("gtk4paintablesink", "pt-vsink")

                a_dec = Gst.ElementFactory.make("uridecodebin3", "pt-adec")
                a_q = Gst.ElementFactory.make("queue", "pt-aq")
                a_conv = Gst.ElementFactory.make("audioconvert", "pt-aconv")
                a_res = Gst.ElementFactory.make("audioresample", "pt-ares")
                a_vol = Gst.ElementFactory.make("volume", "pt-avol")
                a_sink = Gst.ElementFactory.make("autoaudiosink", "pt-asink")

                elems = (v_dec, v_q, v_conv, v_sink, a_dec, a_q, a_conv, a_res, a_vol, a_sink)
                if any(el is None for el in elems):
                    raise RuntimeError("Missing GStreamer elements for adaptive playback")

                v_dec.set_property("uri", stream.video_url)
                a_dec.set_property("uri", stream.audio_url)
                v_q.set_property("max-size-buffers", 0)
                v_q.set_property("max-size-bytes", 0)
                v_q.set_property("max-size-time", 4 * Gst.SECOND)
                a_q.set_property("max-size-buffers", 0)
                a_q.set_property("max-size-bytes", 0)
                a_q.set_property("max-size-time", 4 * Gst.SECOND)
                a_vol.set_property("mute", self._muted)

                for el in elems:
                    pipe.add(el)

                v_q.link(v_conv)
                v_conv.link(v_sink)
                a_q.link(a_conv)
                a_conv.link(a_res)
                a_res.link(a_vol)
                a_vol.link(a_sink)

                v_dec.connect("source-setup", self._configure_soup_source)
                a_dec.connect("source-setup", self._configure_soup_source)
                v_dec.connect("pad-added", self._on_decodebin_pad_added, v_q, "video/")
                a_dec.connect("pad-added", self._on_decodebin_pad_added, a_q, "audio/")

                self._pipeline = pipe
                self._volume_elem = a_vol
                self._sink_elem = v_sink
                paintable = v_sink.get_property("paintable")
                if self._on_paintable:
                    GLib.idle_add(lambda p=paintable: (self._on_paintable(p), False)[1])

            bus = self._pipeline.get_bus()
            if bus is not None:
                bus.add_signal_watch()
                self._bus_watch_id = bus.connect("message", self._on_bus_message)

            target_state = Gst.State.PLAYING if auto_play else Gst.State.PAUSED
            self._pipeline.set_state(target_state)

    def play(self) -> None:
        with self._lock:
            if self._pipeline is not None:
                self._pipeline.set_state(Gst.State.PLAYING)

    def pause(self) -> None:
        with self._lock:
            if self._pipeline is not None:
                self._pipeline.set_state(Gst.State.PAUSED)

    def toggle_play_pause(self) -> None:
        if self._state == "playing":
            self.pause()
        else:
            self.play()

    def seek(self, seconds: float) -> bool:
        _, dur = self.query_position_duration()
        target = max(0.0, float(seconds))
        if dur > 0:
            target = min(max(0.0, dur - 0.5), target)
        with self._lock:
            if self._pipeline is None:
                return False
            pos_ns = max(0, int(target * Gst.SECOND))
            return bool(
                self._pipeline.seek(
                    self._rate,
                    Gst.Format.TIME,
                    Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                    Gst.SeekType.SET,
                    pos_ns,
                    Gst.SeekType.NONE,
                    -1,
                )
            )

    def seek_relative(self, delta_seconds: float) -> bool:
        pos, dur = self.query_position_duration()
        target = max(0.0, pos + delta_seconds)
        if dur > 0:
            target = min(max(0.0, dur - 0.5), target)
        return self.seek(target)

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self._rate = max(0.5, min(2.0, float(rate)))
            if self._pipeline is None:
                return
            pos, _dur = self.query_position_duration()
            pos_ns = max(0, int(pos * Gst.SECOND))
            self._pipeline.seek(
                self._rate,
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                Gst.SeekType.SET,
                pos_ns,
                Gst.SeekType.NONE,
                -1,
            )

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)
            if self._volume_elem is not None:
                self._volume_elem.set_property("mute", self._muted)

    def query_position_duration(self) -> Tuple[float, float]:
        with self._lock:
            pipe = self._pipeline
        if pipe is None:
            return 0.0, 0.0
        ok_p, pos_ns = pipe.query_position(Gst.Format.TIME)
        ok_d, dur_ns = pipe.query_duration(Gst.Format.TIME)
        pos = (pos_ns / Gst.SECOND) if ok_p and pos_ns >= 0 else 0.0
        dur = (dur_ns / Gst.SECOND) if ok_d and dur_ns >= 0 else 0.0
        return pos, dur

    def _stop_locked(self) -> None:
        if self._pipeline is not None:
            bus = self._pipeline.get_bus()
            if bus is not None and self._bus_watch_id is not None:
                try:
                    bus.disconnect(self._bus_watch_id)
                except Exception:
                    pass
                try:
                    bus.remove_signal_watch()
                except Exception:
                    pass
                self._bus_watch_id = None
            try:
                self._pipeline.set_state(Gst.State.NULL)
                self._pipeline.get_state(1 * Gst.SECOND)
            except Exception:
                pass
            self._pipeline = None
        self._volume_elem = None
        self._sink_elem = None
        self._state = "stopped"
        gc.collect()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
            if self._on_paintable:
                GLib.idle_add(lambda: (self._on_paintable(None), False)[1])

"""ModemManager Voice D-Bus, CallAudio routing, and Phosh Notifications for PineCall."""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

MM_BUS = "org.freedesktop.ModemManager1"
MM_OBJ_IFACE = "org.freedesktop.DBus.ObjectManager"
MM_VOICE_IFACE = "org.freedesktop.ModemManager1.Modem.Voice"
MM_CALL_IFACE = "org.freedesktop.ModemManager1.Call"
PROPS_IFACE = "org.freedesktop.DBus.Properties"

CALLAUDIO_BUS = "org.mobian_project.CallAudio"
CALLAUDIO_PATH = "/org/mobian_project/CallAudio"
CALLAUDIO_IFACE = "org.mobian_project.CallAudio"

NOTIFY_BUS = "org.freedesktop.Notifications"
NOTIFY_PATH = "/org/freedesktop/Notifications"
NOTIFY_IFACE = "org.freedesktop.Notifications"

MM_CALL_STATES = {
    0: "unknown",
    1: "dialing",
    2: "ringing_out",
    3: "ringing_in",
    4: "active",
    5: "held",
    6: "waiting",
    7: "terminated",
}

MM_CALL_DIRECTIONS = {
    0: "unknown",
    1: "incoming",
    2: "outgoing",
}

MM_CALL_REASONS = {
    0: "unknown",
    1: "outgoing_started",
    2: "incoming_new",
    3: "accepted",
    4: "terminated",
    5: "refused_or_busy",
    6: "error",
    7: "audio_setup_failed",
    8: "transferred",
    9: "deflected",
}


@dataclass
class CallInfo:
    path: str
    number: str
    direction: str      # incoming | outgoing | unknown
    state: str          # dialing | ringing_out | ringing_in | active | held | waiting | terminated
    state_reason: str = "unknown"


def _run_cmd(cmd: List[str], timeout: float = 5.0) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


class CallAudioClient:
    """Thin D-Bus client for org.mobian_project.CallAudio."""

    def __init__(self) -> None:
        try:
            self._bus: Optional[Gio.DBusConnection] = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            self._bus = None

    def select_mode(self, call_mode: bool) -> bool:
        if self._bus is None:
            return False
        mode_u32 = 1 if call_mode else 0
        try:
            res = self._bus.call_sync(
                CALLAUDIO_BUS,
                CALLAUDIO_PATH,
                CALLAUDIO_IFACE,
                "SelectMode",
                GLib.Variant("(u)", (mode_u32,)),
                GLib.VariantType("(b)"),
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return bool(res.unpack()[0])
        except Exception as exc:
            log.debug("CallAudio SelectMode failed: %s", exc)
            return False

    def mute_mic(self, muted: bool) -> bool:
        if self._bus is None:
            return False
        try:
            res = self._bus.call_sync(
                CALLAUDIO_BUS,
                CALLAUDIO_PATH,
                CALLAUDIO_IFACE,
                "MuteMic",
                GLib.Variant("(b)", (bool(muted),)),
                GLib.VariantType("(b)"),
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return bool(res.unpack()[0])
        except Exception as exc:
            log.debug("CallAudio MuteMic failed: %s", exc)
            return False

    def enable_speaker(self, enabled: bool) -> bool:
        if self._bus is None:
            return False
        try:
            res = self._bus.call_sync(
                CALLAUDIO_BUS,
                CALLAUDIO_PATH,
                CALLAUDIO_IFACE,
                "EnableSpeaker",
                GLib.Variant("(b)", (bool(enabled),)),
                GLib.VariantType("(b)"),
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return bool(res.unpack()[0])
        except Exception as exc:
            log.debug("CallAudio EnableSpeaker failed: %s", exc)
            return False


def send_priority_notification(title: str, body: str, priority: str = "normal") -> bool:
    """Emit a Phosh desktop notification with appropriate urgency level."""
    urgency = 2 if priority in ("high", "critical") else 1
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        hints = {
            "urgency": GLib.Variant("y", urgency),
            "category": GLib.Variant("s", "call.incoming" if priority in ("high", "critical") else "im.received"),
        }
        bus.call_sync(
            NOTIFY_BUS,
            NOTIFY_PATH,
            NOTIFY_IFACE,
            "Notify",
            GLib.Variant(
                "(susssasa{sv}i)",
                (
                    "PineCall",
                    0,
                    "org.pinephone.PineCall",
                    title,
                    body,
                    [],
                    hints,
                    12000 if urgency == 2 else 6000,
                ),
            ),
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True
    except Exception:
        urg_str = "critical" if urgency == 2 else "normal"
        rc, _, _ = _run_cmd(["notify-send", "-u", urg_str, "-a", "PineCall", title, body], timeout=3.0)
        return rc == 0


class ModemVoiceClient:
    """ModemManager1.Modem.Voice D-Bus controller with mmcli fallback."""

    def __init__(self, connect_dbus: bool = True) -> None:
        self._bus: Optional[Gio.DBusConnection] = None
        self._sub_ids: List[int] = []
        self._modem_path: Optional[str] = None
        self._calls: Dict[str, CallInfo] = {}
        self.on_call_added: Optional[Callable[[CallInfo], None]] = None
        self.on_call_state_changed: Optional[Callable[[CallInfo, str, str], None]] = None
        self.on_call_deleted: Optional[Callable[[str], None]] = None

        if connect_dbus:
            self.connect()

    def connect(self) -> bool:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except Exception as exc:
            log.debug("System D-Bus unavailable: %s", exc)
            self._bus = None
            return False

        self.discover_modem()
        self._subscribe_signals()
        self.refresh_calls()
        return self._modem_path is not None

    def close(self) -> None:
        if self._bus is not None:
            for sid in self._sub_ids:
                try:
                    self._bus.signal_unsubscribe(sid)
                except Exception:
                    pass
        self._sub_ids.clear()

    def discover_modem(self) -> Optional[str]:
        if self._bus is not None:
            try:
                res = self._bus.call_sync(
                    MM_BUS,
                    "/org/freedesktop/ModemManager1",
                    MM_OBJ_IFACE,
                    "GetManagedObjects",
                    None,
                    GLib.VariantType("(a{oa{sa{sv}}})"),
                    Gio.DBusCallFlags.NONE,
                    3000,
                    None,
                )
                objs = res.unpack()[0]
                for path, ifaces in objs.items():
                    if path.startswith("/org/freedesktop/ModemManager1/Modem/") and MM_VOICE_IFACE in ifaces:
                        self._modem_path = path
                        return path
            except Exception as exc:
                log.debug("Modem discovery D-Bus error: %s", exc)

        rc, out, _ = _run_cmd(["mmcli", "-L"], timeout=3.0)
        if rc == 0:
            m = re.search(r"(/org/freedesktop/ModemManager1/Modem/\d+)", out)
            if m:
                self._modem_path = m.group(1)
                return self._modem_path
        return None

    def get_modem_summary(self) -> Tuple[bool, str]:
        path = self._modem_path or self.discover_modem()
        if not path:
            return False, "No active cellular modem found"
        rc, out, err = _run_cmd(["mmcli", "-m", path], timeout=3.0)
        if rc != 0:
            return True, f"Modem present at {path} ({err or 'voice interface ready'})"
        state = "?"
        tech = "?"
        for line in out.splitlines():
            if "state:" in line and "power state" not in line and "packet" not in line:
                state = line.split("state:", 1)[1].strip()
            elif "access tech:" in line:
                tech = line.split("access tech:", 1)[1].strip()
        return True, f"Modem {path.rsplit('/', 1)[-1]} ({state}, {tech})"

    def _subscribe_signals(self) -> None:
        if self._bus is None or self._sub_ids:
            return
        self._sub_ids.append(
            self._bus.signal_subscribe(
                MM_BUS,
                MM_VOICE_IFACE,
                "CallAdded",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._handle_call_added_signal,
                None,
            )
        )
        self._sub_ids.append(
            self._bus.signal_subscribe(
                MM_BUS,
                MM_VOICE_IFACE,
                "CallDeleted",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._handle_call_deleted_signal,
                None,
            )
        )
        self._sub_ids.append(
            self._bus.signal_subscribe(
                MM_BUS,
                MM_CALL_IFACE,
                "StateChanged",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._handle_call_state_signal,
                None,
            )
        )

    def _read_call_props(self, call_path: str) -> Optional[CallInfo]:
        if self._bus is not None:
            try:
                res = self._bus.call_sync(
                    MM_BUS,
                    call_path,
                    PROPS_IFACE,
                    "GetAll",
                    GLib.Variant("(s)", (MM_CALL_IFACE,)),
                    GLib.VariantType("(a{sv})"),
                    Gio.DBusCallFlags.NONE,
                    2500,
                    None,
                )
                props = res.unpack()[0]
                return CallInfo(
                    path=call_path,
                    number=str(props.get("Number", "")),
                    direction=MM_CALL_DIRECTIONS.get(int(props.get("Direction", 0)), "unknown"),
                    state=MM_CALL_STATES.get(int(props.get("State", 0)), "unknown"),
                    state_reason=MM_CALL_REASONS.get(int(props.get("StateReason", 0)), "unknown"),
                )
            except Exception:
                pass
        return None

    def refresh_calls(self) -> List[CallInfo]:
        mpath = self._modem_path or self.discover_modem()
        if not mpath or self._bus is None:
            return list(self._calls.values())
        try:
            res = self._bus.call_sync(
                MM_BUS,
                mpath,
                MM_VOICE_IFACE,
                "ListCalls",
                None,
                GLib.VariantType("(ao)"),
                Gio.DBusCallFlags.NONE,
                2500,
                None,
            )
            paths = res.unpack()[0]
            updated: Dict[str, CallInfo] = {}
            for cp in paths:
                info = self._read_call_props(cp)
                if info is not None:
                    updated[cp] = info
            self._calls = updated
        except Exception as exc:
            log.debug("ListCalls failed: %s", exc)
        return list(self._calls.values())

    def _handle_call_added_signal(self, _conn, _sender, _obj_path, _iface, _signal, params, *_args) -> None:
        try:
            call_path = str(params.unpack()[0])
        except Exception:
            return
        info = self._read_call_props(call_path) or CallInfo(path=call_path, number="", direction="incoming", state="ringing_in")
        self._calls[call_path] = info
        if self.on_call_added:
            self.on_call_added(info)

    def _handle_call_deleted_signal(self, _conn, _sender, _obj_path, _iface, _signal, params, *_args) -> None:
        try:
            call_path = str(params.unpack()[0])
        except Exception:
            return
        self._calls.pop(call_path, None)
        if self.on_call_deleted:
            self.on_call_deleted(call_path)

    def _handle_call_state_signal(self, _conn, _sender, obj_path, _iface, _signal, params, *_args) -> None:
        try:
            old_i, new_i, reason_i = params.unpack()
        except Exception:
            return
        old_s = MM_CALL_STATES.get(int(old_i), "unknown")
        new_s = MM_CALL_STATES.get(int(new_i), "unknown")
        reason_s = MM_CALL_REASONS.get(int(reason_i), "unknown")
        info = self._calls.get(obj_path) or self._read_call_props(obj_path) or CallInfo(
            path=obj_path, number="", direction="unknown", state=new_s, state_reason=reason_s
        )
        info.state = new_s
        info.state_reason = reason_s
        self._calls[obj_path] = info
        if self.on_call_state_changed:
            self.on_call_state_changed(info, old_s, reason_s)

    def accept_call(self, call_path: str) -> bool:
        if self._bus is not None:
            try:
                self._bus.call_sync(
                    MM_BUS,
                    call_path,
                    MM_CALL_IFACE,
                    "Accept",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                return True
            except Exception as exc:
                log.warning("D-Bus Accept failed: %s", exc)
        cid = call_path.rsplit("/", 1)[-1]
        rc, _, _ = _run_cmd(["mmcli", "-o", cid, "--accept"], timeout=5.0)
        return rc == 0

    def hangup_call(self, call_path: str) -> bool:
        if self._bus is not None:
            try:
                self._bus.call_sync(
                    MM_BUS,
                    call_path,
                    MM_CALL_IFACE,
                    "Hangup",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                return True
            except Exception as exc:
                log.warning("D-Bus Hangup failed: %s", exc)
        cid = call_path.rsplit("/", 1)[-1]
        rc, _, _ = _run_cmd(["mmcli", "-o", cid, "--hangup"], timeout=5.0)
        return rc == 0

    def send_dtmf(self, call_path: str, digits: str) -> bool:
        clean = re.sub(r"[^0-9A-D*#]", "", (digits or "").upper())
        if not clean:
            return False
        if self._bus is not None:
            try:
                self._bus.call_sync(
                    MM_BUS,
                    call_path,
                    MM_CALL_IFACE,
                    "SendDtmf",
                    GLib.Variant("(s)", (clean,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                return True
            except Exception as exc:
                log.warning("D-Bus SendDtmf failed: %s", exc)
        cid = call_path.rsplit("/", 1)[-1]
        rc, _, _ = _run_cmd(["mmcli", "-o", cid, f"--send-dtmf={clean}"], timeout=5.0)
        return rc == 0

    def create_and_start_call(self, number: str) -> Optional[str]:
        mpath = self._modem_path or self.discover_modem()
        target = re.sub(r"[^0-9+*#]", "", (number or "").strip())
        if not mpath or not target:
            return None
        if self._bus is not None:
            try:
                res = self._bus.call_sync(
                    MM_BUS,
                    mpath,
                    MM_VOICE_IFACE,
                    "CreateCall",
                    GLib.Variant("(a{sv})", ({"number": GLib.Variant("s", target)},)),
                    GLib.VariantType("(o)"),
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                call_path = str(res.unpack()[0])
                self._bus.call_sync(
                    MM_BUS,
                    call_path,
                    MM_CALL_IFACE,
                    "Start",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                self._calls[call_path] = CallInfo(
                    path=call_path, number=target, direction="outgoing", state="dialing"
                )
                return call_path
            except Exception as exc:
                log.warning("D-Bus CreateCall/Start failed: %s", exc)

        rc, out, _ = _run_cmd(["mmcli", "-m", mpath, f"--voice-create-call=number={target}"], timeout=5.0)
        if rc == 0:
            m = re.search(r"(/org/freedesktop/ModemManager1/Call/\d+)", out)
            if m:
                cpath = m.group(1)
                rc2, _, _ = _run_cmd(["mmcli", "-o", cpath.rsplit("/", 1)[-1], "--start"], timeout=5.0)
                if rc2 == 0:
                    return cpath
        return None

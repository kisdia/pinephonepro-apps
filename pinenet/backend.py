"""NetworkManager + WireGuard + Hotspot backend helpers for PineNet."""

from __future__ import annotations

import io
import os
import re
import secrets
import shutil
import string
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import qrcode


HOTSPOT_CON_NAME = "Hotspot"
DEFAULT_WIFI_DEV = "wlan0"
DEFAULT_HOTSPOT_SSID = "PinePhonePro"
DNSMASQ_LEASES_PATHS = (
    Path("/var/lib/NetworkManager/dnsmasq-wlan0.leases"),
    Path("/var/lib/misc/dnsmasq.leases"),
)


@dataclass
class WireGuardTunnel:
    name: str
    uuid: str
    device: str
    state: str
    autoconnect: bool
    ip_address: str = ""
    transfer_summary: str = ""

    @property
    def active(self) -> bool:
        return self.state == "activated"


@dataclass
class CellularStatus:
    wwan_enabled: bool
    device: str
    state: str
    connection: str


@dataclass
class HotspotStatus:
    exists: bool
    active: bool
    connection_name: str
    ssid: str
    password: str
    band: str
    wifi_device: str
    ip_address: str
    client_count: int


def _run_cmd(args: List[str], timeout: float = 15.0) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def _split_nmcli_escaped(line: str) -> List[str]:
    """Split an nmcli `-t` terse line on unescaped colons."""
    fields: List[str] = []
    cur: List[str] = []
    escape = False
    for ch in line:
        if escape:
            cur.append(ch)
            escape = False
        elif ch == "\\":
            escape = True
        elif ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    fields.append("".join(cur))
    return fields


def _get_device_ip4(device: str) -> str:
    if not device or device == "--":
        return ""
    rc, out, _ = _run_cmd(["nmcli", "-t", "-f", "IP4.ADDRESS", "dev", "show", device])
    if rc != 0 or not out:
        return ""
    for line in out.splitlines():
        if line.startswith("IP4.ADDRESS"):
            parts = _split_nmcli_escaped(line)
            if len(parts) >= 2 and parts[1]:
                return parts[1].strip()
    return ""


def _human_bytes(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if val < 1024.0 or unit == "GiB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} GiB"


def _get_wg_transfer(device: str) -> str:
    if not device or device == "--":
        return ""
    rc, out, _ = _run_cmd(["wg", "show", device, "dump"], timeout=3.0)
    if rc != 0 or not out:
        return ""
    rx_total = 0
    tx_total = 0
    lines = out.splitlines()
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) >= 7:
            try:
                rx_total += int(cols[5])
                tx_total += int(cols[6])
            except ValueError:
                pass
    if rx_total == 0 and tx_total == 0:
        return ""
    return f"↓ {_human_bytes(rx_total)} · ↑ {_human_bytes(tx_total)}"


def list_wireguard_tunnels() -> List[WireGuardTunnel]:
    """List all WireGuard profiles configured in NetworkManager."""
    rc, out, _ = _run_cmd(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE,STATE,AUTOCONNECT", "con", "show"]
    )
    if rc != 0 or not out:
        return []
    tunnels: List[WireGuardTunnel] = []
    for line in out.splitlines():
        cols = _split_nmcli_escaped(line)
        if len(cols) < 6:
            continue
        name, uuid, ctype, dev, state, autoconn = cols[:6]
        if ctype != "wireguard":
            continue
        dev_clean = "" if dev in ("", "--") else dev
        active = state == "activated"
        ip_addr = _get_device_ip4(dev_clean) if active else ""
        xfer = _get_wg_transfer(dev_clean) if active else ""
        tunnels.append(
            WireGuardTunnel(
                name=name,
                uuid=uuid,
                device=dev_clean,
                state=state,
                autoconnect=(autoconn.lower() == "yes"),
                ip_address=ip_addr,
                transfer_summary=xfer,
            )
        )
    tunnels.sort(key=lambda t: (not t.active, t.name.lower()))
    return tunnels


def toggle_wireguard(uuid: str, enable: bool) -> Tuple[bool, str]:
    """Bring a NetworkManager WireGuard tunnel up or down."""
    cmd = ["nmcli", "con", "up" if enable else "down", "uuid", uuid]
    rc, out, err = _run_cmd(cmd, timeout=20.0)
    if rc == 0:
        return True, out or ("VPN connected" if enable else "VPN disconnected")
    return False, err or out or "Failed to toggle WireGuard"


def set_wireguard_autoconnect(uuid: str, autoconnect: bool) -> Tuple[bool, str]:
    """Set whether a WireGuard tunnel auto-connects on startup/network changes."""
    rc, out, err = _run_cmd(
        ["nmcli", "con", "modify", "uuid", uuid, "connection.autoconnect", "yes" if autoconnect else "no"]
    )
    if rc == 0:
        return True, "Autoconnect updated"
    return False, err or out or "Failed to update autoconnect"


def _validate_wg_conf_text(conf_text: str) -> None:
    if "[Interface]" not in conf_text or "[Peer]" not in conf_text:
        raise ValueError("WireGuard config must contain both [Interface] and [Peer] sections.")
    if "PrivateKey" not in conf_text:
        raise ValueError("WireGuard config is missing PrivateKey in [Interface].")


def import_wireguard_file(path: str) -> Tuple[bool, str]:
    """Validate and import a WireGuard .conf file into NetworkManager."""
    src = Path(path)
    if not src.is_file():
        return False, f"File not found: {path}"
    try:
        content = src.read_text(encoding="utf-8", errors="replace")
        _validate_wg_conf_text(content)
    except Exception as exc:
        return False, str(exc)

    # nmcli requires filename stem to be a valid Linux interface name (<= 15 chars, [a-zA-Z0-9_-])
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]", "_", src.stem)[:15].strip("_-") or "wg0"
    if src.stem == safe_stem and src.suffix == ".conf":
        rc, out, err = _run_cmd(["nmcli", "con", "import", "type", "wireguard", "file", str(src)])
        if rc == 0:
            return True, out or f"Imported {safe_stem}"
        return False, err or out or "Failed to import WireGuard config"

    return import_wireguard_text(safe_stem, content)


def import_wireguard_text(name: str, conf_text: str) -> Tuple[bool, str]:
    """Import WireGuard configuration text under a sanitized tunnel name."""
    try:
        _validate_wg_conf_text(conf_text)
    except ValueError as exc:
        return False, str(exc)

    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", (name or "").strip())[:15].strip("_-")
    if not safe_name:
        safe_name = "wg0"

    tmpdir = Path(tempfile.mkdtemp(prefix="pinenet-wg-"))
    try:
        os.chmod(tmpdir, 0o700)
        conf_path = tmpdir / f"{safe_name}.conf"
        conf_path.write_text(conf_text.strip() + "\n", encoding="utf-8")
        os.chmod(conf_path, 0o600)
        rc, out, err = _run_cmd(["nmcli", "con", "import", "type", "wireguard", "file", str(conf_path)])
        if rc == 0:
            return True, out or f"Imported {safe_name}"
        return False, err or out or "Failed to import WireGuard config"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def delete_wireguard(uuid: str) -> Tuple[bool, str]:
    """Delete a WireGuard tunnel profile from NetworkManager."""
    rc, out, err = _run_cmd(["nmcli", "con", "delete", "uuid", uuid])
    if rc == 0:
        return True, out or "Tunnel deleted"
    return False, err or out or "Failed to delete tunnel"


def generate_hotspot_password(length: int = 12) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def get_cellular_status() -> CellularStatus:
    """Query WWAN radio and modem connection state."""
    rc_radio, out_radio, _ = _run_cmd(["nmcli", "radio", "wwan"])
    wwan_on = (rc_radio == 0 and out_radio.strip().lower() == "enabled")

    rc_dev, out_dev, _ = _run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev", "status"])
    dev_name = ""
    dev_state = "unavailable"
    conn_name = ""
    if rc_dev == 0 and out_dev:
        for line in out_dev.splitlines():
            cols = _split_nmcli_escaped(line)
            if len(cols) >= 4 and cols[1] in ("gsm", "cdma"):
                dev_name = cols[0]
                dev_state = cols[2]
                conn_name = "" if cols[3] in ("", "--") else cols[3]
                break
    return CellularStatus(
        wwan_enabled=wwan_on,
        device=dev_name,
        state=dev_state,
        connection=conn_name,
    )


def set_cellular_enabled(enabled: bool) -> Tuple[bool, str]:
    """Enable or disable mobile cellular data radio via NetworkManager."""
    rc, out, err = _run_cmd(["nmcli", "radio", "wwan", "on" if enabled else "off"], timeout=15.0)
    if rc == 0:
        return True, "Mobile data enabled" if enabled else "Mobile data disabled"
    return False, err or out or "Failed to toggle mobile data"


def _detect_wifi_device() -> str:
    rc, out, _ = _run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE", "dev", "status"])
    if rc == 0 and out:
        for line in out.splitlines():
            cols = _split_nmcli_escaped(line)
            if len(cols) >= 2 and cols[1] == "wifi":
                return cols[0]
    return DEFAULT_WIFI_DEV


def _count_hotspot_clients(wifi_dev: str) -> int:
    for lease_path in DNSMASQ_LEASES_PATHS:
        if lease_path.exists():
            try:
                lines = [ln for ln in lease_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                return len(lines)
            except Exception:
                pass
    rc, out, _ = _run_cmd(["ip", "-4", "neigh", "show", "dev", wifi_dev], timeout=3.0)
    if rc == 0 and out:
        active_lines = [
            ln for ln in out.splitlines() if any(st in ln for st in ("REACHABLE", "STALE", "DELAY", "PROBE"))
        ]
        return len(active_lines)
    return 0


def _find_hotspot_connection_name() -> Optional[str]:
    # Prefer standard "Hotspot" profile first, or any active AP+shared Wi-Fi profile
    rc, out, _ = _run_cmd(["nmcli", "-t", "-f", "NAME,TYPE,STATE", "con", "show"])
    if rc != 0 or not out:
        return None
    wifi_names: List[str] = []
    for line in out.splitlines():
        cols = _split_nmcli_escaped(line)
        if len(cols) >= 3 and cols[1] == "802-11-wireless":
            wifi_names.append(cols[0])
    if HOTSPOT_CON_NAME in wifi_names:
        return HOTSPOT_CON_NAME
    for name in wifi_names:
        rc2, mode_out, _ = _run_cmd(["nmcli", "-g", "802-11-wireless.mode", "con", "show", name])
        if rc2 == 0 and mode_out.strip() == "ap":
            return name
    return None


def get_hotspot_status() -> HotspotStatus:
    """Read current NetworkManager Wi-Fi Hotspot configuration and active state."""
    wifi_dev = _detect_wifi_device()
    con_name = _find_hotspot_connection_name()
    if not con_name:
        return HotspotStatus(
            exists=False,
            active=False,
            connection_name=HOTSPOT_CON_NAME,
            ssid=DEFAULT_HOTSPOT_SSID,
            password=generate_hotspot_password(),
            band="bg",
            wifi_device=wifi_dev,
            ip_address="",
            client_count=0,
        )

    rc, out, _ = _run_cmd(
        [
            "nmcli",
            "-s",
            "-g",
            "802-11-wireless.ssid,802-11-wireless-security.psk,802-11-wireless.band,connection.interface-name",
            "con",
            "show",
            con_name,
        ]
    )
    lines = out.splitlines() if rc == 0 else []
    ssid = (lines[0].strip() if len(lines) > 0 and lines[0].strip() else DEFAULT_HOTSPOT_SSID)
    password = (lines[1].strip() if len(lines) > 1 and lines[1].strip() else generate_hotspot_password())
    band = (lines[2].strip() if len(lines) > 2 and lines[2].strip() in ("bg", "a") else "bg")
    iface = (lines[3].strip() if len(lines) > 3 and lines[3].strip() else wifi_dev)

    rc_act, out_act, _ = _run_cmd(["nmcli", "-t", "-f", "NAME,DEVICE", "con", "show", "--active"])
    active = False
    active_dev = iface
    if rc_act == 0 and out_act:
        for line in out_act.splitlines():
            cols = _split_nmcli_escaped(line)
            if len(cols) >= 2 and cols[0] == con_name:
                active = True
                if cols[1] and cols[1] != "--":
                    active_dev = cols[1]
                break

    ip_addr = _get_device_ip4(active_dev) if active else ""
    clients = _count_hotspot_clients(active_dev) if active else 0
    return HotspotStatus(
        exists=True,
        active=active,
        connection_name=con_name,
        ssid=ssid,
        password=password,
        band=band,
        wifi_device=iface,
        ip_address=ip_addr,
        client_count=clients,
    )


def save_hotspot_profile(
    ssid: str,
    password: str,
    band: str = "bg",
    wifi_dev: Optional[str] = None,
) -> Tuple[bool, str]:
    """Create or update the NetworkManager 'Hotspot' AP shared connection without activating it."""
    clean_ssid = (ssid or "").strip()
    if not clean_ssid or len(clean_ssid.encode("utf-8")) > 32:
        return False, "Hotspot name (SSID) must be between 1 and 32 bytes."
    clean_psk = password or ""
    if len(clean_psk) < 8 or len(clean_psk) > 63:
        return False, "WPA2 password must be 8 to 63 characters."
    clean_band = band if band in ("bg", "a") else "bg"
    dev = wifi_dev or _detect_wifi_device()

    con_name = _find_hotspot_connection_name() or HOTSPOT_CON_NAME
    rc_chk, _, _ = _run_cmd(["nmcli", "con", "show", con_name])
    if rc_chk == 0:
        cmd = [
            "nmcli",
            "con",
            "modify",
            con_name,
            "connection.interface-name",
            dev,
            "connection.autoconnect",
            "no",
            "802-11-wireless.mode",
            "ap",
            "802-11-wireless.band",
            clean_band,
            "802-11-wireless.ssid",
            clean_ssid,
            "802-11-wireless-security.key-mgmt",
            "wpa-psk",
            "802-11-wireless-security.psk",
            clean_psk,
            "ipv4.method",
            "shared",
            "ipv6.method",
            "ignore",
        ]
    else:
        cmd = [
            "nmcli",
            "con",
            "add",
            "type",
            "wifi",
            "ifname",
            dev,
            "con-name",
            con_name,
            "autoconnect",
            "no",
            "ssid",
            clean_ssid,
            "--",
            "802-11-wireless.mode",
            "ap",
            "802-11-wireless.band",
            clean_band,
            "wifi-sec.key-mgmt",
            "wpa-psk",
            "wifi-sec.psk",
            clean_psk,
            "ipv4.method",
            "shared",
            "ipv6.method",
            "ignore",
        ]
    rc, out, err = _run_cmd(cmd, timeout=15.0)
    if rc == 0:
        return True, f"Saved hotspot profile '{con_name}'"
    return False, err or out or "Failed to save hotspot profile"


def toggle_hotspot(
    enable: bool,
    ssid: str,
    password: str,
    band: str = "bg",
    ensure_cellular: bool = True,
) -> Tuple[bool, str]:
    """Turn Wi-Fi hotspot on or off, optionally enabling WWAN cellular data first."""
    dev = _detect_wifi_device()
    con_name = _find_hotspot_connection_name() or HOTSPOT_CON_NAME
    if enable:
        ok, msg = save_hotspot_profile(ssid=ssid, password=password, band=band, wifi_dev=dev)
        if not ok:
            return False, msg
        if ensure_cellular:
            set_cellular_enabled(True)
        con_name = _find_hotspot_connection_name() or HOTSPOT_CON_NAME
        rc, out, err = _run_cmd(["nmcli", "con", "up", con_name], timeout=25.0)
        if rc == 0:
            return True, f"Hotspot '{ssid}' is active"
        return False, err or out or "Failed to start Wi-Fi hotspot"

    rc, out, err = _run_cmd(["nmcli", "con", "down", con_name], timeout=15.0)
    # Try reconnecting Wi-Fi client mode to saved networks after stopping hotspot
    _run_cmd(["nmcli", "dev", "connect", dev], timeout=10.0)
    if rc == 0:
        return True, "Hotspot stopped"
    return False, err or out or "Failed to stop hotspot"


def _escape_wifi_qr(val: str) -> str:
    return val.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace(":", "\\:")


def build_wifi_qr_png_bytes(ssid: str, password: str) -> bytes:
    """Render a PNG Wi-Fi QR code payload (WIFI:T:WPA;S:...;P:...;;)."""
    payload = f"WIFI:T:WPA;S:{_escape_wifi_qr(ssid)};P:{_escape_wifi_qr(password)};;"
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

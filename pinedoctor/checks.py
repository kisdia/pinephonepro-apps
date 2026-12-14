"""Pure-Python system diagnostics, live telemetry, and fix/optimization checks for PinePhone Pro."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from .sudo_manager import SudoSession

CommandRunner = Callable[[Sequence[str], float], Tuple[int, str, str]]


def default_runner(cmd: Sequence[str], timeout: float = 4.0) -> Tuple[int, str, str]:
    """Run a quick read-only probe command safely with timeout."""
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as exc:
        return 1, "", str(exc)


@dataclass
class TelemetrySnapshot:
    timestamp: str
    kernel_release: str
    uptime_str: str
    load_1m: float
    battery_status: str
    battery_pct: int
    battery_voltage_mv: int
    battery_current_ma: int
    battery_temp_c: float
    battery_wear_pct: float
    cpu_temp_c: float
    gpu_temp_c: float
    mem_used_mb: int
    mem_total_mb: int
    mem_avail_mb: int
    swap_used_mb: int
    swap_total_mb: int
    root_used_pct: int
    root_avail_gb: float
    modem_state: str
    modem_tech: str
    modem_signal: int
    modem_operator: str
    modem_usb_control: str


@dataclass
class DiagnosticItem:
    id: str
    category: str          # battery | modem | thermal | memory | storage | kernel | services
    title: str
    status: str            # ok | info | warn | error
    summary: str
    details: str = ""
    current_value: str = ""
    recommended_value: str = ""
    fix_available: bool = False
    requires_root: bool = False
    fix_label: str = ""
    fix_command: str = ""
    is_optimization: bool = False


def compute_health_score(items: Sequence[DiagnosticItem]) -> int:
    """Compute a 0-100 health & optimization score from diagnostic findings."""
    score = 100
    for it in items:
        if it.status == "error":
            score -= 20
        elif it.status == "warn":
            score -= 8
        elif it.status == "info" and it.fix_available:
            score -= 3
    return max(0, min(100, score))


def _read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def _read_int(path: Path, default: int = 0) -> int:
    raw = _read_text(path, "")
    try:
        return int(raw, 0)
    except ValueError:
        return default


def _parse_bracketed_option(raw: str) -> str:
    """Extract the active '[value]' token from kernel sysfs option lists."""
    m = re.search(r"\[([^\]]+)\]", raw)
    return m.group(1).strip() if m else raw.strip()


def _safe_exists(path: Path) -> Optional[bool]:
    """Return True/False if path is stat-able, or None if permission is denied."""
    try:
        return path.exists()
    except OSError:
        return None


def export_report_markdown(telemetry: TelemetrySnapshot, items: Sequence[DiagnosticItem]) -> str:
    """Render a shareable Markdown system health and diagnostics report."""
    score = compute_health_score(items)
    dev_title = "OnePlus 6 / SDM845" if "sdm845" in telemetry.kernel_release else "PinePhone Pro"
    lines = [
        f"# {dev_title} System Diagnostics Report",
        "",
        f"- **Generated:** {telemetry.timestamp}",
        f"- **Health Score:** {score}/100",
        f"- **Kernel:** `{telemetry.kernel_release}`",
        f"- **Uptime / Load:** {telemetry.uptime_str} (1m load `{telemetry.load_1m:.2f}`)",
        f"- **Battery:** {telemetry.battery_pct}% ({telemetry.battery_status}), "
        f"{telemetry.battery_voltage_mv} mV, {telemetry.battery_current_ma:+d} mA, "
        f"{telemetry.battery_temp_c:.1f} °C, wear {telemetry.battery_wear_pct:.0f}%",
        f"- **Thermals:** CPU {telemetry.cpu_temp_c:.1f} °C, GPU {telemetry.gpu_temp_c:.1f} °C",
        f"- **Memory / Swap:** {telemetry.mem_used_mb}/{telemetry.mem_total_mb} MiB RAM "
        f"({telemetry.mem_avail_mb} MiB avail), {telemetry.swap_used_mb}/{telemetry.swap_total_mb} MiB swap",
        f"- **Cellular:** {telemetry.modem_state} ({telemetry.modem_tech}, {telemetry.modem_signal}%, "
        f"{telemetry.modem_operator}, USB `power/control={telemetry.modem_usb_control}`)",
        "",
        "## Checks & Optimizations",
        "",
    ]
    for it in items:
        badge = it.status.upper()
        lines.append(f"### [{badge}] {it.title} (`{it.category}`)")
        lines.append(f"- **Summary:** {it.summary}")
        if it.current_value:
            lines.append(f"- **Current:** {it.current_value}")
        if it.recommended_value:
            lines.append(f"- **Recommended:** {it.recommended_value}")
        if it.details:
            lines.append(f"- **Details:** {it.details}")
        if it.fix_available and it.fix_command:
            lines.append(f"- **Fix ({'sudo' if it.requires_root else 'user'}):** `{it.fix_command}`")
        lines.append("")
    return "\n".join(lines)


class SystemDiagnostics:
    """Runs non-destructive PinePhone Pro diagnostics and applies approved fixes."""

    BLOAT_USER_SERVICES = (
        "org.gnome.SettingsDaemon.Smartcard.service",
        "org.gnome.SettingsDaemon.PrintNotifications.service",
        "org.gnome.SettingsDaemon.Wacom.service",
        "org.gnome.SettingsDaemon.Sharing.service",
        "org.gnome.SettingsDaemon.Color.service",
        "gvfs-afc-volume-monitor.service",
        "gvfs-gphoto2-volume-monitor.service",
        "gvfs-goa-volume-monitor.service",
        "evolution-calendar-factory.service",
        "evolution-source-registry.service",
    )

    BRCM_SLEEP_HOOK_REL = Path("lib/systemd/system-sleep/50-pinephone-brcmfmac.sh")
    SLEEP_CONF_REL = Path("systemd/sleep.conf.d/10-pinedoctor-sleep.conf")

    def __init__(
        self,
        *,
        sys_root: Path = Path("/sys"),
        etc_root: Path = Path("/etc"),
        proc_root: Path = Path("/proc"),
        home_dir: Optional[Path] = None,
        patches_dir: Optional[Path] = None,
        firmware_root: Path = Path("/usr/lib/firmware"),
        usr_root: Path = Path("/usr"),
        runner: CommandRunner = default_runner,
    ) -> None:
        self.firmware_root = firmware_root
        self.usr_root = usr_root
        self.sys_root = sys_root
        self.etc_root = etc_root
        self.proc_root = proc_root
        self.home_dir = home_dir or Path.home()
        self.patches_dir = patches_dir or Path("/home/mobian/pinephonepro-apps/patches")
        self.runner = runner
        self._cached_kernel_release: Optional[str] = None
        self._cached_platform: Optional[str] = None

    def _detect_platform(self) -> str:
        """Detect hardware platform: 'sdm845' (OnePlus 6 / Qualcomm) or 'pinephone_pro'."""
        if self._cached_platform is not None:
            return self._cached_platform
        # Check kernel release first (also works cleanly in unit test mocks)
        if self._cached_kernel_release is None:
            rc_u, uname_out, _ = self.runner(["uname", "-r"], 2.0)
            self._cached_kernel_release = uname_out if rc_u == 0 and uname_out else os.uname().release
        kern = (self._cached_kernel_release or "").lower()
        if "rockchip" in kern:
            self._cached_platform = "pinephone_pro"
            return self._cached_platform
        if "sdm845" in kern or "qcom" in kern:
            self._cached_platform = "sdm845"
            return self._cached_platform
        # Fallback to sysfs power_supply & device-tree
        psu_root = self.sys_root / "class" / "power_supply"
        if (psu_root / "rk818-battery").is_dir():
            self._cached_platform = "pinephone_pro"
            return self._cached_platform
        if (psu_root / "bq27411-0").is_dir() or (psu_root / "pmi8998-charger").is_dir():
            self._cached_platform = "sdm845"
            return self._cached_platform
        compat = _read_text(self.proc_root / "device-tree" / "compatible", "").replace("\x00", " ").lower()
        if "qcom,sdm845" in compat or "oneplus,enchilada" in compat:
            self._cached_platform = "sdm845"
        else:
            self._cached_platform = "pinephone_pro"
        return self._cached_platform

    @property
    def is_sdm845(self) -> bool:
        return self._detect_platform() == "sdm845"

    def _wifi_driver_name(self) -> str:
        drv_link = self.sys_root / "class" / "net" / "wlan0" / "device" / "driver"
        try:
            if drv_link.exists():
                return drv_link.resolve().name
        except OSError:
            pass
        return "ath10k_snoc" if self.is_sdm845 else "brcmfmac"

    def _find_battery_dir(self) -> Optional[Path]:
        psu_root = self.sys_root / "class" / "power_supply"
        pref = psu_root / "rk818-battery"
        if pref.is_dir():
            return pref
        if psu_root.is_dir():
            for child in sorted(psu_root.iterdir()):
                if _read_text(child / "type").lower() == "battery":
                    return child
        return None

    def _find_eg25_usb_dirs(self) -> List[Path]:
        usb_root = self.sys_root / "bus" / "usb" / "devices"
        out: List[Path] = []
        if not usb_root.is_dir():
            return out
        for dev in sorted(usb_root.iterdir()):
            vid = _read_text(dev / "idVendor").lower()
            pid = _read_text(dev / "idProduct").lower()
            if vid == "2c7c" and pid == "0125":
                out.append(dev)
        return out

    def _read_thermals(self) -> dict[str, float]:
        temps: dict[str, float] = {}
        th_root = self.sys_root / "class" / "thermal"
        if not th_root.is_dir():
            return temps
        for zone in sorted(th_root.glob("thermal_zone*")):
            ztype = _read_text(zone / "type")
            milli = _read_int(zone / "temp", -1)
            if ztype and milli >= 0:
                temps[ztype] = milli / 1000.0
        return temps

    def _read_meminfo_mb(self) -> tuple[int, int, int, int, int]:
        meminfo: dict[str, int] = {}
        for line in _read_text(self.proc_root / "meminfo").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                vals = parts[1].strip().split()
                if vals and vals[0].isdigit():
                    meminfo[parts[0]] = int(vals[0]) // 1024
        tot = meminfo.get("MemTotal", 0)
        avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used = max(0, tot - avail)
        st = meminfo.get("SwapTotal", 0)
        sf = meminfo.get("SwapFree", 0)
        su = max(0, st - sf)
        return used, tot, avail, su, st

    def _query_modem_quick(self) -> tuple[str, str, int, str, str]:
        rc, out, _ = self.runner(["mmcli", "-m", "any"], 2.5)
        if rc != 0 or not out:
            return "stopped/missing", "--", 0, "--", "--"
        out = re.sub(r"\x1b\[[0-9;]*m", "", out)
        state = "--"
        tech = "--"
        sig = 0
        op = "--"
        path = "--"
        for line in out.splitlines():
            if "path:" in line and "/Modem/" in line:
                path = line.split("path:", 1)[1].strip().rsplit("/", 1)[-1]
            elif "state:" in line and "power state" not in line and "packet service" not in line:
                state = line.split("state:", 1)[1].strip()
            elif "access tech:" in line:
                tech = line.split("access tech:", 1)[1].strip()
            elif "signal quality:" in line:
                m = re.search(r"(\d+)\s*%", line)
                if m:
                    sig = int(m.group(1))
            elif "operator name:" in line:
                op = line.split("operator name:", 1)[1].strip()
        return f"{state} (Modem/{path})" if path != "--" else state, tech, sig, op, path

    def collect_telemetry(self) -> TelemetrySnapshot:
        """Collect fast hardware, battery, thermal, memory, and cellular snapshot."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if self._cached_kernel_release is None:
            rc_u, uname_out, _ = self.runner(["uname", "-r"], 2.0)
            self._cached_kernel_release = uname_out if rc_u == 0 and uname_out else os.uname().release
        kernel = self._cached_kernel_release

        up_sec = 0.0
        up_raw = _read_text(self.proc_root / "uptime").split()
        if up_raw:
            try:
                up_sec = float(up_raw[0])
            except ValueError:
                up_sec = 0.0
        hrs, rem = divmod(int(up_sec), 3600)
        mins = rem // 60
        uptime_str = f"{hrs}h {mins:02d}m" if hrs else f"{mins}m"

        load_1m = 0.0
        la = _read_text(self.proc_root / "loadavg").split()
        if la:
            try:
                load_1m = float(la[0])
            except ValueError:
                pass

        bdir = self._find_battery_dir()
        b_status = _read_text(bdir / "status", "Unknown") if bdir else "Unavailable"
        b_pct = _read_int(bdir / "capacity", 0) if bdir else 0
        b_v_uv = _read_int(bdir / "voltage_now", 0) if bdir else 0
        b_c_ua = _read_int(bdir / "current_now", 0) if bdir else 0
        b_t_tenth = _read_int(bdir / "temp", 0) if bdir else 0
        b_full = _read_int(bdir / "charge_full", 0) if bdir else 0
        b_design = _read_int(bdir / "charge_full_design", 0) if bdir else 0
        wear = (b_full * 100.0 / b_design) if (b_full > 0 and b_design > 0) else 100.0

        therms = self._read_thermals()
        cpu_temp = therms.get("cpu-thermal", 0.0)
        if cpu_temp <= 0.0:
            cpu_vals = [
                v for k, v in therms.items()
                if re.match(r"^(cpu\d+|cluster\d+)-thermal$", k) and v > 0.0
            ]
            if cpu_vals:
                cpu_temp = max(cpu_vals)
        gpu_temp = therms.get("gpu-thermal", 0.0)
        if gpu_temp <= 0.0:
            gpu_vals = [
                v for k, v in therms.items()
                if k.startswith("gpu-") and v > 0.0
            ]
            if gpu_vals:
                gpu_temp = max(gpu_vals)
        bat_temp = (
            (b_t_tenth / 10.0)
            if b_t_tenth
            else therms.get("rk818-battery", therms.get("bq27411-0", 0.0))
        )

        m_used, m_tot, m_avail, s_used, s_tot = self._read_meminfo_mb()
        try:
            du = shutil.disk_usage("/")
            root_pct = int(round((du.used * 100.0) / max(1, du.total)))
            root_avail_gb = du.free / (1024.0 ** 3)
        except OSError:
            root_pct, root_avail_gb = 0, 0.0

        m_state, m_tech, m_sig, m_op, _ = self._query_modem_quick()
        if self.is_sdm845:
            usb_ctrl = "qcom-soc (integrated)"
        else:
            eg25_dirs = self._find_eg25_usb_dirs()
            usb_ctrl = _read_text(eg25_dirs[0] / "power" / "control", "n/a") if eg25_dirs else "not attached"

        return TelemetrySnapshot(
            timestamp=now_str,
            kernel_release=kernel,
            uptime_str=uptime_str,
            load_1m=load_1m,
            battery_status=b_status,
            battery_pct=b_pct,
            battery_voltage_mv=b_v_uv // 1000 if b_v_uv > 10000 else b_v_uv,
            battery_current_ma=b_c_ua // 1000 if abs(b_c_ua) > 10000 else b_c_ua,
            battery_temp_c=bat_temp,
            battery_wear_pct=wear,
            cpu_temp_c=cpu_temp,
            gpu_temp_c=gpu_temp,
            mem_used_mb=m_used,
            mem_total_mb=m_tot,
            mem_avail_mb=m_avail,
            swap_used_mb=s_used,
            swap_total_mb=s_tot,
            root_used_pct=root_pct,
            root_avail_gb=root_avail_gb,
            modem_state=m_state,
            modem_tech=m_tech,
            modem_signal=m_sig,
            modem_operator=m_op,
            modem_usb_control=usb_ctrl,
        )

    def run_all_diagnostics(self, telemetry: Optional[TelemetrySnapshot] = None) -> tuple[TelemetrySnapshot, List[DiagnosticItem]]:
        """Execute all checks and return (telemetry, ordered list of diagnostic items)."""
        snap = telemetry or self.collect_telemetry()
        items: List[DiagnosticItem] = [
            self._check_kernel_battery_patch(snap),
            self._check_battery_health(snap),
            self._check_deep_sleep_suspend(),
            self._check_wifi_sleep_hook(),
            self._check_modem_status(snap),
            self._check_modem_usb_power(),
            self._check_mms_config(),
            self._check_cpu_governor(),
            self._check_thermal_policy(snap),
            self._check_thp_mglru(),
            self._check_zram_vm(snap),
            self._check_vm_writeback_watermark(),
            self._check_earlyoom(),
            self._check_mmc_io_scheduler(),
            self._check_disk_space(snap),
            self._check_sensor_irq_polling(),
            self._check_wifi_bt_firmware(),
            self._check_wifi_tcp_modules(),
            self._check_kernel_driver_roadmap(),
            self._check_journald_cap(),
            self._check_user_bloat_daemons(),
            self._check_system_idle_services(),
            self._check_power_profiles_daemon(),
            self._check_failed_services(),
            self._check_crash_logs(),
            self._check_camera_gps_permissions(),
            self._check_heavy_processes(),
        ]
        if self.is_sdm845:
            items.append(self._check_oneplus6_speaker_audio())
        order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
        items.sort(key=lambda x: (order.get(x.status, 9), x.category, x.title))
        return snap, items

    # ------------------------------------------------------------------
    # Individual Checks
    # ------------------------------------------------------------------
    def _check_kernel_battery_patch(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        kernel = snap.kernel_release
        if self.is_sdm845:
            bdir = self._find_battery_dir()
            bname = bdir.name if bdir else "battery"
            return DiagnosticItem(
                id="kernel_battery_patch",
                category="battery",
                title="SDM845 Kernel & Battery Fuel Gauge",
                status="ok",
                current_value=f"{kernel} ({bname})",
                recommended_value="Mobian sdm845 mainline kernel",
                summary="Running Qualcomm SDM845 kernel with native bq27411 fuel gauge and pmi8998 charger.",
                details="PinePhone Pro RK818/6.18-rockchip patches are not needed on OnePlus 6.",
            )
        rc, dpkg_out, _ = self.runner(["dpkg-query", "-W", "-f=${Package} ${Status}\n", "linux-image-*"], 2.5)
        has_618 = "linux-image-6.18-rockchip" in dpkg_out
        has_rk818_patch = (self.patches_dir / "rk818_battery.patch").exists()
        has_dwc3_patch = (self.patches_dir / "dwc3_core.patch").exists()

        if "6.18" in kernel:
            notes = []
            if has_rk818_patch:
                notes.append("rk818_battery.patch (raw rsoc avoids premature 0% shutoffs; note: STATUS_FULL triggers early during CV taper)")
            if has_dwc3_patch:
                notes.append("dwc3_core.patch (allows USB DWC3 S3 deep sleep)")
            return DiagnosticItem(
                id="kernel_battery_patch",
                category="battery",
                title="Patched 6.18 Kernel & Battery Driver",
                status="ok",
                current_value=kernel,
                recommended_value="6.18-rockchip (patched)",
                summary="Running patched 6.18-rockchip kernel with RK818 SoC and DWC3 suspend fixes.",
                details="; ".join(notes) or "Fallback kernel 6.12-rockchip remains available in U-Boot.",
            )
        if has_618:
            cmd = (
                "sed -i 's/^U_BOOT_DEFAULT=.*/U_BOOT_DEFAULT=\"l0\"/' /etc/u-boot-menu/conf.d/99-pinephonepro.conf "
                "&& u-boot-update"
            )
            return DiagnosticItem(
                id="kernel_battery_patch",
                category="battery",
                title="Patched 6.18 Kernel Not Booted",
                status="warn",
                current_value=kernel,
                recommended_value="6.18-rockchip",
                summary="6.18-rockchip battery/suspend kernel is installed, but phone booted older kernel.",
                details="Without 6.18 patches, rk818 dsoc reports ~30% low and deep sleep can fail.",
                fix_available=True,
                requires_root=True,
                fix_label="Set Default Kernel & Reboot Needed",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="kernel_battery_patch",
            category="battery",
            title="Stock Kernel (No 6.18 Battery Patch)",
            status="info",
            current_value=kernel,
            recommended_value="Patched 6.18-rockchip",
            summary="Stock kernel active; patched 6.18-rockchip can recover ~30% stranded SoC + deep sleep.",
            details=f"Patch sources archived in {self.patches_dir}.",
        )

    def _check_battery_health(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        mv = snap.battery_voltage_mv
        st = snap.battery_status
        wear = snap.battery_wear_pct
        temp_c = snap.battery_temp_c
        cur = f"{snap.battery_pct}% ({st}), {mv} mV, {snap.battery_current_ma:+d} mA, {temp_c:.1f}°C, {wear:.0f}% health"
        if st == "Discharging" and 0 < mv < 3600:
            return DiagnosticItem(
                id="battery_health",
                category="battery",
                title="Low Battery Voltage Under Load",
                status="warn",
                current_value=cur,
                recommended_value=">= 3650 mV on battery for flash/13MP camera",
                summary="Battery voltage is low; high camera/flash or LTE TX bursts risk RK818 brownout.",
                details="Connect charger before heavy camera/flash sessions or build tasks.",
            )
        if temp_c > 42.0 or wear < 75.0:
            return DiagnosticItem(
                id="battery_health",
                category="battery",
                title="Battery Thermal / Wear Advisory",
                status="warn",
                current_value=cur,
                recommended_value="Temp < 42°C, Capacity > 75%",
                summary="Elevated battery temperature or noticeable cell wear detected.",
            )
        return DiagnosticItem(
            id="battery_health",
            category="battery",
            title="Battery Telemetry & Health",
            status="ok",
            current_value=cur,
            recommended_value="Normal operating envelope",
            summary="Battery voltage, current, temperature, and cell capacity look healthy.",
        )

    def get_sleep_mode(self) -> Tuple[str, str, str]:
        """Return (active_mode, persisted_mode, raw_mem_sleep) for kernel suspend."""
        raw_mem = _read_text(self.sys_root / "power" / "mem_sleep", "unknown")
        active = _parse_bracketed_option(raw_mem) if raw_mem != "unknown" else "unknown"
        if active not in ("deep", "s2idle"):
            active = "deep" if "[deep]" in raw_mem else ("s2idle" if "[s2idle]" in raw_mem else active)

        persisted = "default"
        conf_text = _read_text(self.etc_root / self.SLEEP_CONF_REL, "")
        for line in conf_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("MemorySleepMode="):
                val = stripped.split("=", 1)[1].strip()
                if val in ("deep", "s2idle"):
                    persisted = val
                break
        return active, persisted, raw_mem

    def build_sleep_mode_command(self, mode: str) -> str:
        """Build the root shell command to switch and persist `deep` or `s2idle` sleep."""
        if mode not in ("deep", "s2idle"):
            raise ValueError(f"Unsupported sleep mode: {mode!r}")
        return (
            "mkdir -p /etc/systemd/sleep.conf.d && "
            f"printf '[Sleep]\\nMemorySleepMode={mode}\\n' > /etc/systemd/sleep.conf.d/10-pinedoctor-sleep.conf && "
            f"echo {mode} > {self.sys_root}/power/mem_sleep"
        )

    def set_sleep_mode(self, mode: str, sudo: SudoSession) -> Tuple[bool, str]:
        """Switch and persist kernel sleep mode (`deep` or `s2idle`) via SudoSession."""
        cmd = self.build_sleep_mode_command(mode)
        rc, out = sudo.run_command(cmd, use_sudo=True, timeout=20.0)
        if rc == 0:
            return True, out or f"Switched sleep mode to {mode}."
        return False, out or f"Sleep mode change failed with exit code {rc}."

    def build_wifi_sleep_hook_command(self) -> str:
        """Build root command installing the systemd-sleep brcmfmac teardown hook."""
        script = (
            "#!/bin/sh\n"
            "# PinePhone Pro safer Wi-Fi teardown across deep suspend/resume\n"
            "PATH=/usr/sbin:/usr/bin:/sbin:/bin\n"
            'case "$1" in\n'
            "    pre)\n"
            '        logger -t pinephone-sleep "pre-$2: unloading brcmfmac_wcc and brcmfmac"\n'
            "        if command -v ip >/dev/null 2>&1; then\n"
            "            ip link set wlan0 down 2>/dev/null || true\n"
            "        elif command -v ifconfig >/dev/null 2>&1; then\n"
            "            ifconfig wlan0 down 2>/dev/null || true\n"
            "        fi\n"
            "        modprobe -r brcmfmac_wcc 2>/dev/null || true\n"
            "        modprobe -r brcmfmac 2>/dev/null || true\n"
            "        ;;\n"
            "    post)\n"
            '        logger -t pinephone-sleep "post-$2: reloading brcmfmac"\n'
            "        modprobe brcmfmac 2>/dev/null || true\n"
            "        modprobe brcmfmac_wcc 2>/dev/null || true\n"
            "        ;;\n"
            "esac\n"
            "exit 0\n"
        )
        escaped = script.replace("'", "'\"'\"'")
        return (
            "mkdir -p /usr/lib/systemd/system-sleep && "
            f"printf '%s' '{escaped}' > /usr/lib/systemd/system-sleep/50-pinephone-brcmfmac.sh && "
            "chmod 0755 /usr/lib/systemd/system-sleep/50-pinephone-brcmfmac.sh"
        )

    def _check_deep_sleep_suspend(self) -> DiagnosticItem:
        active_mode, persisted_mode, mem_sleep = self.get_sleep_mode()
        rc, gs_out, _ = self.runner(["gsettings", "get", "sm.puri.phosh", "enable-suspend"], 2.0)
        suspend_enabled = (rc == 0 and gs_out.strip().lower() == "true")
        supports_deep = "deep" in mem_sleep

        if not supports_deep and active_mode == "s2idle":
            if rc == 0 and not suspend_enabled:
                return DiagnosticItem(
                    id="deep_sleep_suspend",
                    category="battery",
                    title="Phosh Auto-Suspend Disabled",
                    status="info",
                    current_value=f"sm.puri.phosh enable-suspend=false, mem_sleep={mem_sleep}",
                    recommended_value="enable-suspend=true on battery",
                    summary="Hardware s2idle low-power sleep is supported, but Phosh auto-suspend is off.",
                    fix_available=True,
                    requires_root=False,
                    fix_label="Enable Auto-Suspend",
                    fix_command="gsettings set sm.puri.phosh enable-suspend true",
                    is_optimization=True,
                )
            return DiagnosticItem(
                id="deep_sleep_suspend",
                category="battery",
                title="Sleep Mode: s2idle (Native Hardware Idle)",
                status="ok",
                current_value=f"mem_sleep={mem_sleep}, enable-suspend={gs_out or 'unknown'}",
                recommended_value="[s2idle] + enable-suspend=true",
                summary="SDM845 uses native PSCI/RPMh s2idle suspend for low-power standby.",
            )

        if active_mode == "s2idle" and persisted_mode == "s2idle":
            return DiagnosticItem(
                id="deep_sleep_suspend",
                category="battery",
                title="Sleep Mode: s2idle (Most Reliable)",
                status="ok",
                current_value=f"mem_sleep={mem_sleep}, persisted=s2idle, enable-suspend={gs_out or 'unknown'}",
                recommended_value="s2idle (reliable) or deep (battery)",
                summary="s2idle sleep mode is intentionally selected to prevent RK3399/RK818 deep-sleep hangs (higher standby draw).",
            )
        if active_mode != "deep":
            return DiagnosticItem(
                id="deep_sleep_suspend",
                category="battery",
                title="Kernel Deep Sleep Not Active",
                status="warn",
                current_value=f"mem_sleep={mem_sleep}, persisted={persisted_mode}",
                recommended_value="[deep]",
                summary="System sleep uses s2idle instead of deep sleep, draining 200-400 mA in standby.",
                fix_available=True,
                requires_root=True,
                fix_label="Enable Deep Sleep",
                fix_command=self.build_sleep_mode_command("deep"),
                is_optimization=True,
            )
        if rc == 0 and not suspend_enabled:
            return DiagnosticItem(
                id="deep_sleep_suspend",
                category="battery",
                title="Phosh Auto-Suspend Disabled",
                status="info",
                current_value="sm.puri.phosh enable-suspend=false, mem_sleep=[deep]",
                recommended_value="enable-suspend=true on battery",
                summary="Kernel deep sleep works, but Phosh auto-suspend is off (high standby drain).",
                details="Enabling Phosh auto-suspend activates ~10-25 mA deep sleep when idle.",
                fix_available=True,
                requires_root=False,
                fix_label="Enable Auto-Suspend",
                fix_command="gsettings set sm.puri.phosh enable-suspend true",
                is_optimization=True,
            )
        return DiagnosticItem(
            id="deep_sleep_suspend",
            category="battery",
            title="Deep Sleep & Phosh Suspend",
            status="ok",
            current_value=f"mem_sleep={mem_sleep}, persisted={persisted_mode}, enable-suspend={gs_out or 'unknown'}",
            recommended_value="[deep] + enable-suspend=true",
            summary="Deep S3 sleep and Phosh suspend are properly configured.",
        )

    def _check_wifi_sleep_hook(self) -> DiagnosticItem:
        if self.is_sdm845:
            drv = self._wifi_driver_name()
            return DiagnosticItem(
                id="wifi_sleep_hook",
                category="battery",
                title=f"Wi-Fi Suspend Handling ({drv})",
                status="ok",
                current_value=f"driver={drv} (native suspend)",
                recommended_value="Native driver suspend (no brcmfmac hook)",
                summary=f"Qualcomm {drv} Wi-Fi suspends natively; PinePhone Pro brcmfmac teardown hook is not needed.",
            )
        active_mode, _, _ = self.get_sleep_mode()
        hook = self.usr_root / self.BRCM_SLEEP_HOOK_REL
        exists = hook.is_file()
        executable = exists and os.access(hook, os.X_OK)
        has_brcm = exists and ("brcmfmac" in _read_text(hook, ""))
        if not exists or not executable or not has_brcm:
            return DiagnosticItem(
                id="wifi_sleep_hook",
                category="battery",
                title="Wi-Fi Deep Suspend Hook Missing",
                status="warn" if active_mode == "deep" else "info",
                current_value=f"hook={'yes' if exists else 'no'}, exec={'yes' if executable else 'no'}",
                recommended_value=f"/{self.BRCM_SLEEP_HOOK_REL} (0755)",
                summary="Unloading brcmfmac_wcc + brcmfmac in systemd-sleep prevents SDIO deep-suspend deadlocks.",
                details="Without clean SDIO Wi-Fi teardown before deep S3 entry, RK3399/AP6255 can hang on suspend.",
                fix_available=True,
                requires_root=True,
                fix_label="Install Wi-Fi Sleep Hook",
                fix_command=self.build_wifi_sleep_hook_command(),
                is_optimization=True,
            )
        return DiagnosticItem(
            id="wifi_sleep_hook",
            category="battery",
            title="Wi-Fi Suspend Teardown Hook",
            status="ok",
            current_value=f"{hook} (0755, brcmfmac_wcc + brcmfmac)",
            recommended_value="installed & executable",
            summary="brcmfmac Wi-Fi driver is cleanly unloaded before sleep and reloaded on wake.",
        )

    def _check_modem_status(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        rc_r, radio_out, _ = self.runner(["nmcli", "radio", "wwan"], 2.0)
        wwan_on = rc_r == 0 and radio_out.strip().lower() == "enabled"
        rc_mm, mm_out, _ = self.runner(["systemctl", "is-active", "ModemManager"], 2.0)
        mm_active = mm_out.strip() == "active"

        if self.is_sdm845:
            qcom_daemons = ("qrtr-ns", "pd-mapper", "rmtfs", "tqftpserv")
            down = []
            for svc in qcom_daemons:
                _, st_out, _ = self.runner(["systemctl", "is-active", svc], 2.0)
                if st_out.strip() != "active":
                    down.append(f"{svc}={st_out.strip() or 'down'}")
            if not wwan_on:
                return DiagnosticItem(
                    id="modem_status",
                    category="modem",
                    title="Cellular WWAN Radio Disabled",
                    status="warn",
                    current_value="nmcli radio wwan: disabled",
                    recommended_value="enabled",
                    summary="Mobile data radio is turned off in NetworkManager.",
                    fix_available=True,
                    requires_root=False,
                    fix_label="Enable WWAN",
                    fix_command="nmcli radio wwan on",
                )
            if not mm_active or down or "stopped" in snap.modem_state or "missing" in snap.modem_state:
                return DiagnosticItem(
                    id="modem_status",
                    category="modem",
                    title="Qualcomm Modem Services Degraded",
                    status="error",
                    current_value=f"modem={snap.modem_state}, ModemManager={mm_out or 'down'}, issues={', '.join(down) or 'none'}",
                    recommended_value="ModemManager + qrtr-ns/pd-mapper/rmtfs/tqftpserv active",
                    summary="Qualcomm SDM845 modem or QRTR support daemons need recovery.",
                    fix_available=True,
                    requires_root=True,
                    fix_label="Restart ModemManager",
                    fix_command="systemctl restart qrtr-ns pd-mapper rmtfs tqftpserv ModemManager",
                )
            if snap.modem_state.startswith("failed"):
                return DiagnosticItem(
                    id="modem_status",
                    category="modem",
                    title="Qualcomm 4G Modem Ready (No SIM)",
                    status="info",
                    current_value=f"{snap.modem_state} (ModemManager + QRTR active)",
                    recommended_value="Insert SIM card for cellular registration",
                    summary="SDM845 modem and Qualcomm QRTR/IPA daemons are active; waiting for SIM card.",
                )
            return DiagnosticItem(
                id="modem_status",
                category="modem",
                title="Qualcomm 4G Cellular Modem",
                status="ok",
                current_value=f"{snap.modem_state}, {snap.modem_tech} {snap.modem_signal}% ({snap.modem_operator})",
                recommended_value="registered / connected",
                summary="SDM845 qcom-soc modem, QRTR services, and ModemManager are healthy.",
            )

        rc_eg, eg_out, _ = self.runner(["systemctl", "is-active", "eg25-manager"], 2.0)
        eg_active = eg_out.strip() == "active"

        if not wwan_on:
            return DiagnosticItem(
                id="modem_status",
                category="modem",
                title="Cellular WWAN Radio Disabled",
                status="warn",
                current_value="nmcli radio wwan: disabled",
                recommended_value="enabled",
                summary="Mobile data radio is turned off in NetworkManager.",
                fix_available=True,
                requires_root=False,
                fix_label="Enable WWAN",
                fix_command="nmcli radio wwan on",
            )
        if not eg_active or not mm_active or "stopped" in snap.modem_state or "missing" in snap.modem_state:
            return DiagnosticItem(
                id="modem_status",
                category="modem",
                title="4G Cellular Modem Stopped / Unreachable",
                status="error",
                current_value=f"modem={snap.modem_state}, eg25-manager={eg_out or 'down'}, ModemManager={mm_out or 'down'}",
                recommended_value="connected / registered",
                summary="Quectel EG25-G modem or telephony daemon stopped responding.",
                fix_available=True,
                requires_root=True,
                fix_label="Recover Modem",
                fix_command="nmcli radio wwan on; systemctl restart eg25-manager && sleep 4 && systemctl restart ModemManager",
            )
        if "Modem/0" not in snap.modem_state and "Modem/" in snap.modem_state:
            return DiagnosticItem(
                id="modem_status",
                category="modem",
                title="4G Modem Online (Post-Reset Re-enumeration)",
                status="warn",
                current_value=f"{snap.modem_state}, {snap.modem_tech} {snap.modem_signal}% ({snap.modem_operator})",
                recommended_value="Stable Modem/0 without USB resets",
                summary="Modem recovered after an earlier USB disconnect (Modem/0 -> new index).",
                details="Apply the EG25 USB power/persist rule below to prevent future drops.",
            )
        return DiagnosticItem(
            id="modem_status",
            category="modem",
            title="4G Cellular Modem & Registration",
            status="ok",
            current_value=f"{snap.modem_state}, {snap.modem_tech} {snap.modem_signal}% ({snap.modem_operator})",
            recommended_value="registered / connected",
            summary="EG25-G modem, eg25-manager, and ModemManager are healthy and registered.",
        )

    def _check_modem_usb_power(self) -> DiagnosticItem:
        if self.is_sdm845:
            return DiagnosticItem(
                id="modem_usb_power",
                category="modem",
                title="Integrated Qualcomm Modem Power (QRTR/IPA)",
                status="ok",
                current_value="qcom-soc integrated modem (no USB EG25-G)",
                recommended_value="Integrated QRTR/IPA transport",
                summary="OnePlus 6 uses an integrated SDM845 modem; Quectel EG25-G USB persist rules are not needed.",
            )
        devs = self._find_eg25_usb_dirs()
        rule_path = self.etc_root / "udev" / "rules.d" / "81-modem-eg25-ppp.rules"
        dropin_path = self.etc_root / "systemd" / "system" / "eg25-manager.service.d" / "restart.conf"
        ctrl = _read_text(devs[0] / "power" / "control", "n/a") if devs else "missing"
        persist = _read_text(devs[0] / "power" / "persist", "n/a") if devs else "missing"
        delay = _read_text(devs[0] / "power" / "autosuspend_delay_ms", "n/a") if devs else "missing"

        fix_script = self.patches_dir / "fix-eg25-modem.sh"
        fix_cmd = str(fix_script) if fix_script.exists() else (
            'printf \'ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", '
            'TEST=="power/control", ATTR{power/control}="on"\\n'
            'ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", '
            'TEST=="power/autosuspend_delay_ms", ATTR{power/autosuspend_delay_ms}="-1"\\n'
            'ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", '
            'TEST=="power/persist", ATTR{power/persist}="1"\\n\' > /etc/udev/rules.d/81-modem-eg25-ppp.rules '
            '&& udevadm control --reload-rules'
        )

        if ctrl == "auto" or persist == "0" or not rule_path.exists() or not dropin_path.exists():
            return DiagnosticItem(
                id="modem_usb_power",
                category="modem",
                title="EG25 USB Autosuspend / Persist Misconfigured",
                status="warn",
                current_value=f"control={ctrl}, persist={persist}, delay={delay}ms, rule={'yes' if rule_path.exists() else 'no'}",
                recommended_value="control=on, persist=1, autosuspend=-1 + 81-modem-eg25-ppp.rules",
                summary="3-second USB autosuspend + persist=0 on stock firmware causes random 4G modem disconnects.",
                details="Stock 80-modem-eg25.rules only applies control=on/persist=1 for community_fw serials.",
                fix_available=True,
                requires_root=True,
                fix_label="Fix EG25 USB Rule",
                fix_command=fix_cmd,
            )
        return DiagnosticItem(
            id="modem_usb_power",
            category="modem",
            title="EG25 USB Power & Persist Hardening",
            status="ok",
            current_value=f"control={ctrl}, persist={persist}, rule=installed",
            recommended_value="control=on, persist=1",
            summary="EG25-G USB autosuspend is disabled and USB persist is enabled.",
        )

    def _check_mms_config(self) -> DiagnosticItem:
        mms_cfg = self.home_dir / ".mms" / "modemmanager" / "mms"
        rc_m, mms_st, _ = self.runner(["systemctl", "--user", "is-active", "mmsd-tng"], 2.0)
        active = mms_st.strip() == "active"
        text = _read_text(mms_cfg)
        invalid = ("mms.invalid" in text) or ("apn.invalid" in text) or not text

        if invalid or not active:
            cmd = (
                "systemctl --user stop mmsd-tng; "
                f"python3 -c 'from pathlib import Path; p=Path(\"{mms_cfg}\"); "
                "t=p.read_text() if p.exists() else \"\"; "
                "t=t.replace(\"http://mms.invalid\",\"http://mms.um.three.co.uk:10021/mmsc\")"
                ".replace(\"apn.invalid\",\"3internet\")"
                ".replace(\"CarrierMMSProxy=NULL\",\"CarrierMMSProxy=mms.three.co.uk:8799\"); "
                "p.write_text(t)'; "
                "systemctl --user start mmsd-tng"
            )
            return DiagnosticItem(
                id="mms_config",
                category="modem",
                title="MMS Daemon (mmsd-tng) Unconfigured",
                status="warn",
                current_value=f"mmsd-tng={mms_st or 'inactive'}, placeholder={'yes' if invalid else 'no'}",
                recommended_value="Valid CarrierMMSC + matching MMS_APN",
                summary="Placeholder MMS config causes Bearer Handler errors in chatty/mmsdtng.",
                fix_available=True,
                requires_root=False,
                fix_label="Configure MMS",
                fix_command=cmd,
            )
        return DiagnosticItem(
            id="mms_config",
            category="modem",
            title="MMS Configuration & mmsd-tng",
            status="ok",
            current_value="mmsd-tng=active, valid MMSC/APN",
            recommended_value="active + matching APN",
            summary="MMS daemon is active with a valid carrier MMSC and APN.",
        )

    def _check_cpu_governor(self) -> DiagnosticItem:
        cpu_base = self.sys_root / "devices" / "system" / "cpu" / "cpufreq"
        g0 = _read_text(cpu_base / "policy0" / "scaling_governor", "unknown")
        g4 = _read_text(cpu_base / "policy4" / "scaling_governor", "unknown")
        rl0 = _read_text(cpu_base / "policy0" / "schedutil" / "rate_limit_us", "?")
        rl4 = _read_text(cpu_base / "policy4" / "schedutil" / "rate_limit_us", "?")
        rl0_int = _read_int(cpu_base / "policy0" / "schedutil" / "rate_limit_us", 0)
        rl4_int = _read_int(cpu_base / "policy4" / "schedutil" / "rate_limit_us", 0)
        gpu_poll_p = self.sys_root / "class" / "devfreq" / "ff9a0000.gpu" / "polling_interval"
        if not gpu_poll_p.exists():
            alt_gpu = self.sys_root / "class" / "devfreq" / "5000000.gpu" / "polling_interval"
            if alt_gpu.exists():
                gpu_poll_p = alt_gpu
        gpu_poll_int = _read_int(gpu_poll_p, 0) if gpu_poll_p.exists() else None
        conf = self.etc_root / "tmpfiles.d" / "cpufreq-schedutil.conf"
        needs_opt = (
            g0 != "schedutil"
            or g4 != "schedutil"
            or not conf.exists()
            or (0 < rl0_int < 6000)
            or (0 < rl4_int < 4000)
            or (gpu_poll_int is not None and 0 < gpu_poll_int < 100)
        )
        if needs_opt:
            lines = [
                "w /sys/devices/system/cpu/cpufreq/policy0/scaling_governor - - - - schedutil",
                "w /sys/devices/system/cpu/cpufreq/policy4/scaling_governor - - - - schedutil",
                "w /sys/devices/system/cpu/cpufreq/policy0/schedutil/rate_limit_us - - - - 10000",
                "w /sys/devices/system/cpu/cpufreq/policy4/schedutil/rate_limit_us - - - - 5000",
            ]
            if gpu_poll_p.exists():
                lines.append(f"w {gpu_poll_p} - - - - 100")
            body = "\\n".join(lines) + "\\n"
            cmd = (
                f"printf '{body}' > /etc/tmpfiles.d/cpufreq-schedutil.conf "
                "&& systemd-tmpfiles --create /etc/tmpfiles.d/cpufreq-schedutil.conf"
            )
            gpu_cur = f", gpu_poll={gpu_poll_int}ms" if gpu_poll_int is not None else ""
            return DiagnosticItem(
                id="cpu_governor",
                category="thermal",
                title="CPU/GPU DVFS Rate-Limit Optimization",
                status="info",
                current_value=f"p0={g0} ({rl0}us), p4={g4} ({rl4}us){gpu_cur}, tmpfiles={'yes' if conf.exists() else 'no'}",
                recommended_value="schedutil p0=10000us, p4=5000us, gpu_poll=100ms",
                summary="Raising schedutil & GPU devfreq intervals curbs I2C PMIC/regulator IRQ storms (~430 IRQs/s measured at 2000us).",
                details="Applies balanced DVFS rate limits on Cortex-A53/A72 + Panfrost devfreq and persists via tmpfiles.d.",
                fix_available=True,
                requires_root=True,
                fix_label="Tune CPU/GPU DVFS",
                fix_command=cmd,
                is_optimization=True,
            )
        gpu_cur = f", gpu_poll={gpu_poll_int}ms" if gpu_poll_int is not None else ""
        return DiagnosticItem(
            id="cpu_governor",
            category="thermal",
            title="CPU/GPU DVFS & Governor (big.LITTLE)",
            status="ok",
            current_value=f"p0={g0} ({rl0}us), p4={g4} ({rl4}us){gpu_cur}",
            recommended_value="schedutil p0=10000us, p4=5000us, gpu_poll=100ms",
            summary="CPU schedutil rate limits and GPU devfreq polling interval are persisted for low-IRQ efficiency.",
        )

    def _check_thermal_policy(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        th_root = self.sys_root / "class" / "thermal"
        max_t = max(snap.cpu_temp_c, snap.gpu_temp_c)

        if self.is_sdm845:
            mglru_ttl = _read_int(self.sys_root / "kernel" / "mm" / "lru_gen" / "min_ttl_ms", 0)
            conf = self.etc_root / "tmpfiles.d" / "pinephonepro-thermal-vm.conf"
            if max_t >= 85.0:
                return DiagnosticItem(
                    id="thermal_policy",
                    category="thermal",
                    title="High SDM845 Temperature Alert",
                    status="error",
                    current_value=f"CPU {snap.cpu_temp_c:.1f}°C, GPU {snap.gpu_temp_c:.1f}°C",
                    recommended_value="< 75°C",
                    summary="Snapdragon 845 SoC is running hot; heavy loads will throttle.",
                )
            if max_t >= 72.0 or mglru_ttl < 1000 or not conf.exists():
                cmd = (
                    "printf 'w /sys/kernel/mm/lru_gen/min_ttl_ms - - - - 1000\\n' "
                    "> /etc/tmpfiles.d/pinephonepro-thermal-vm.conf && systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-thermal-vm.conf"
                )
                return DiagnosticItem(
                    id="thermal_policy",
                    category="thermal",
                    title="SoC Thermals & MGLRU Working-Set Protection",
                    status="warn" if max_t >= 72.0 else "info",
                    current_value=f"CPU {snap.cpu_temp_c:.1f}°C, GPU {snap.gpu_temp_c:.1f}°C, mglru_min_ttl={mglru_ttl}ms",
                    recommended_value="step_wise (SDM845 default) + MGLRU min_ttl_ms=1000",
                    summary="Set MGLRU min_ttl_ms=1000 ms while keeping native SDM845 thermal zones intact.",
                    fix_available=True,
                    requires_root=True,
                    fix_label="Set MGLRU Protection",
                    fix_command=cmd,
                    is_optimization=True,
                )
            return DiagnosticItem(
                id="thermal_policy",
                category="thermal",
                title="SoC Thermals & MGLRU",
                status="ok",
                current_value=f"CPU {snap.cpu_temp_c:.1f}°C, GPU {snap.gpu_temp_c:.1f}°C (mglru={mglru_ttl}ms)",
                recommended_value="< 72°C, MGLRU min_ttl_ms=1000",
                summary="SDM845 thermal zones and MGLRU working-set protection are healthy.",
            )

        policies = [_read_text(th_root / f"thermal_zone{i}" / "policy", "?") for i in (0, 1, 2)]
        conf = self.etc_root / "tmpfiles.d" / "pinephonepro-thermal-vm.conf"

        if max_t >= 82.0:
            return DiagnosticItem(
                id="thermal_policy",
                category="thermal",
                title="High SoC Temperature Alert",
                status="error",
                current_value=f"CPU {snap.cpu_temp_c:.1f}°C, GPU {snap.gpu_temp_c:.1f}°C, policies={policies}",
                recommended_value="< 75°C, policy=power_allocator",
                summary="SoC is running dangerously hot; heavy loads will throttle or risk brownouts.",
            )
        if max_t >= 70.0 or any(p not in ("power_allocator", "?") for p in policies) or not conf.exists():
            cmd = (
                "printf 'w /sys/class/thermal/thermal_zone0/policy - - - - power_allocator\\n"
                "w /sys/class/thermal/thermal_zone1/policy - - - - power_allocator\\n"
                "w /sys/class/thermal/thermal_zone2/policy - - - - power_allocator\\n"
                "w /sys/kernel/mm/lru_gen/min_ttl_ms - - - - 1000\\n' "
                "> /etc/tmpfiles.d/pinephonepro-thermal-vm.conf && systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-thermal-vm.conf"
            )
            return DiagnosticItem(
                id="thermal_policy",
                category="thermal",
                title="Thermal Governor Optimization",
                status="warn" if max_t >= 70.0 else "info",
                current_value=f"CPU {snap.cpu_temp_c:.1f}°C, policies={','.join(policies)}, conf={'yes' if conf.exists() else 'no'}",
                recommended_value="power_allocator + MGLRU min_ttl_ms=1000",
                summary="power_allocator gives smoother RK3399 throttling than step_wise.",
                fix_available=True,
                requires_root=True,
                fix_label="Apply Thermal Policy",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="thermal_policy",
            category="thermal",
            title="SoC Thermals & Governor",
            status="ok",
            current_value=f"CPU {snap.cpu_temp_c:.1f}°C, GPU {snap.gpu_temp_c:.1f}°C (power_allocator)",
            recommended_value="< 70°C, power_allocator",
            summary="SoC temperatures and power_allocator thermal governors are optimal.",
        )

    def _check_zram_vm(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        swaps = _read_text(self.proc_root / "swaps")
        has_zram = "zram0" in swaps
        swappiness = _read_text(self.proc_root / "sys" / "vm" / "swappiness", "?")
        vfs_cp = _read_text(self.proc_root / "sys" / "vm" / "vfs_cache_pressure", "?")
        mglru = _read_text(self.sys_root / "kernel" / "mm" / "lru_gen" / "min_ttl_ms", "n/a")
        sysctl_conf = self.etc_root / "sysctl.d" / "99-pinephonepro-zram.conf"

        if not has_zram or swappiness != "100" or vfs_cp != "50" or not sysctl_conf.exists():
            cmd = (
                "printf 'vm.page-cluster = 0\\nvm.swappiness = 100\\n"
                "vm.dirty_background_ratio = 5\\nvm.dirty_ratio = 10\\n"
                "vm.vfs_cache_pressure = 50\\nkernel.printk = 3 4 1 3\\n' "
                "> /etc/sysctl.d/99-pinephonepro-zram.conf && sysctl --system"
            )
            return DiagnosticItem(
                id="zram_vm",
                category="memory",
                title="ZRAM & VM Memory Optimization",
                status="warn" if not has_zram else "info",
                current_value=f"zram={'yes' if has_zram else 'no'}, swappiness={swappiness}, vfs_cache_pressure={vfs_cp}, mglru={mglru}",
                recommended_value="zram0 active, swappiness=100, vfs_cache_pressure=50",
                summary="Tune ZRAM/VM sysctls to avoid 4 GB RAM pressure stalls and eMMC dirty-write freezes.",
                fix_available=True,
                requires_root=True,
                fix_label="Apply VM Tuning",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="zram_vm",
            category="memory",
            title="ZRAM Swap & VM Tuning",
            status="ok",
            current_value=f"zram0 ({snap.swap_total_mb} MiB), swappiness={swappiness}, vfs_cache={vfs_cp}, mglru={mglru}ms",
            recommended_value="zram0 + tuned VM sysctls",
            summary="Compressed ZRAM swap and low-stall VM parameters are active.",
        )

    def _check_earlyoom(self) -> DiagnosticItem:
        rc, out, _ = self.runner(["systemctl", "is-active", "earlyoom"], 2.0)
        active = out.strip() == "active"
        conf = _read_text(self.etc_root / "default" / "earlyoom")
        protects_core = ("phosh" in conf) and ("ModemManager" in conf)
        if not active or not protects_core:
            cmd = (
                "apt-get install -y earlyoom && "
                "printf 'EARLYOOM_ARGS=\"-m 5 -s 10 -r 60 --avoid \\x27(^|/)(phosh|phoc|pipewire|wireplumber|dbus-daemon|systemd|ModemManager|eg25-manager|qrtr-ns|pd-mapper|rmtfs|tqftpserv|sshd)$\\x27\"\\n' "
                "> /etc/default/earlyoom && systemctl enable --now earlyoom"
            )
            return DiagnosticItem(
                id="earlyoom_guard",
                category="memory",
                title="EarlyOOM Crash Guard",
                status="warn" if not active else "info",
                current_value=f"earlyoom={out or 'inactive'}, protects_phosh_modem={protects_core}",
                recommended_value="active + protecting phosh/phoc/ModemManager/modem daemons",
                summary="EarlyOOM prevents out-of-memory lockups while keeping cellular/shell alive.",
                fix_available=True,
                requires_root=True,
                fix_label="Configure EarlyOOM",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="earlyoom_guard",
            category="memory",
            title="EarlyOOM Memory Guard",
            status="ok",
            current_value="active (protects phosh, phoc, ModemManager, modem daemons)",
            recommended_value="active",
            summary="EarlyOOM is guarding system responsiveness without killing telephony/shell.",
        )

    def _check_disk_space(self, snap: TelemetrySnapshot) -> DiagnosticItem:
        pct = snap.root_used_pct
        if pct >= 92:
            st = "error"
            msg = "Root filesystem is critically full; upgrades, logs, and camera saves may fail."
        elif pct >= 80:
            st = "warn"
            msg = "Root filesystem is over 80% full; consider clearing caches or old media."
        else:
            st = "ok"
            msg = "Plenty of free eMMC storage available."
        return DiagnosticItem(
            id="disk_space",
            category="storage",
            title="Root Storage Capacity",
            status=st,
            current_value=f"{pct}% used ({snap.root_avail_gb:.1f} GiB free)",
            recommended_value="< 80% used",
            summary=msg,
        )

    def _check_journald_cap(self) -> DiagnosticItem:
        conf = self.etc_root / "systemd" / "journald.conf.d" / "50-size.conf"
        text = _read_text(conf)
        if not conf.exists() or "SystemMaxUse=" not in text:
            cmd = (
                "mkdir -p /etc/systemd/journald.conf.d && "
                "printf '[Journal]\\nSystemMaxUse=100M\\nRuntimeMaxUse=32M\\n' "
                "> /etc/systemd/journald.conf.d/50-size.conf && "
                "systemctl restart systemd-journald && journalctl --vacuum-size=100M"
            )
            return DiagnosticItem(
                id="journald_cap",
                category="storage",
                title="Systemd Journal Size Cap",
                status="info",
                current_value="uncapped (no 50-size.conf)",
                recommended_value="SystemMaxUse=100M",
                summary="Capping journal logs reduces eMMC wear and prevents multi-GB log growth.",
                fix_available=True,
                requires_root=True,
                fix_label="Cap Journal (100M)",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="journald_cap",
            category="storage",
            title="Systemd Journal Size Cap",
            status="ok",
            current_value="50-size.conf present",
            recommended_value="SystemMaxUse=100M",
            summary="Systemd journal size is capped to protect eMMC storage.",
        )

    def _check_user_bloat_daemons(self) -> DiagnosticItem:
        unmasked: List[str] = []
        for unit in self.BLOAT_USER_SERVICES:
            rc, out, _ = self.runner(["systemctl", "--user", "is-enabled", unit], 1.5)
            state = out.strip()
            if rc == 0 and state not in ("masked", "not-found", ""):
                unmasked.append(unit)
        autostart = self.home_dir / ".config" / "autostart" / "org.gnome.Software.desktop"
        sw_hidden = "Hidden=true" in _read_text(autostart)
        if unmasked or not sw_hidden:
            units_str = " ".join(self.BLOAT_USER_SERVICES)
            cmd = (
                f"mkdir -p {self.home_dir}/.config/autostart && "
                f"printf '[Desktop Entry]\\nType=Application\\nName=Software\\nHidden=true\\n' > {autostart} && "
                f"for u in {units_str}; do systemctl --user stop \"$u\" 2>/dev/null || true; systemctl --user mask \"$u\"; done"
            )
            return DiagnosticItem(
                id="user_bloat_daemons",
                category="storage",
                title="Unused Desktop Session Daemons",
                status="info",
                current_value=f"{len(unmasked)} active/unmasked, gnome-software hidden={sw_hidden}",
                recommended_value="Masked (keeps evolution-addressbook-factory for Calls)",
                summary="Masking unused smartcard/wacom/print/calendar daemons frees RAM & wakeups.",
                details=f"Remaining: {', '.join(unmasked[:4])}" if unmasked else "Hide GNOME Software autostart.",
                fix_available=True,
                requires_root=False,
                fix_label="Mask Unused Daemons",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="user_bloat_daemons",
            category="storage",
            title="Session Daemon Trim",
            status="ok",
            current_value="Unused desktop daemons masked",
            recommended_value="Masked",
            summary="Unused GNOME/GVFS session background services are trimmed.",
        )

    def _check_system_idle_services(self) -> DiagnosticItem:
        slow: List[str] = []
        for svc in ("NetworkManager-wait-online.service", "fwupd.service", "docker.service"):
            rc, out, _ = self.runner(["systemctl", "is-enabled", svc], 1.5)
            if out.strip() == "enabled":
                slow.append(svc)
        if slow:
            return DiagnosticItem(
                id="system_idle_services",
                category="storage",
                title="Slow Boot / Heavy Idle Services Enabled",
                status="info",
                current_value=", ".join(slow),
                recommended_value="disabled/masked (docker socket-activated only)",
                summary="Disabling wait-online/fwupd/eager-docker saves ~100+ MiB RAM and faster boot.",
                fix_available=True,
                requires_root=True,
                fix_label="Disable Heavy Idle Units",
                fix_command=(
                    "systemctl disable --now NetworkManager-wait-online.service 2>/dev/null || true; "
                    "systemctl disable --now fwupd-refresh.timer fwupd.service 2>/dev/null || true; "
                    "systemctl mask fwupd.service fwupd-refresh.service 2>/dev/null || true; "
                    "if systemctl list-unit-files docker.socket >/dev/null 2>&1; then "
                    "systemctl disable --now docker.service containerd.service 2>/dev/null || true; "
                    "systemctl enable --now docker.socket 2>/dev/null || true; fi"
                ),
                is_optimization=True,
            )
        return DiagnosticItem(
            id="system_idle_services",
            category="storage",
            title="System Boot & Idle Services",
            status="ok",
            current_value="wait-online / fwupd / docker.service disabled",
            recommended_value="optimized",
            summary="Heavy idle services and boot blockers are disabled or socket-activated.",
        )

    def _check_power_profiles_daemon(self) -> DiagnosticItem:
        rc, out, _ = self.runner(["systemctl", "is-active", "power-profiles-daemon"], 2.0)
        active = rc == 0 and out.strip() == "active"
        if not active:
            return DiagnosticItem(
                id="power_profiles_daemon",
                category="services",
                title="Power Profiles Daemon Not Active",
                status="info",
                current_value=f"power-profiles-daemon={out or 'inactive'}",
                recommended_value="active (enabled)",
                summary="Installing power-profiles-daemon resolves gsd-power DBus warnings and enables Phosh power-saver profiles.",
                fix_available=True,
                requires_root=True,
                fix_label="Install Power Profiles",
                fix_command="apt-get update && apt-get install -y power-profiles-daemon && systemctl enable --now power-profiles-daemon",
                is_optimization=True,
            )
        return DiagnosticItem(
            id="power_profiles_daemon",
            category="services",
            title="Power Profiles Daemon",
            status="ok",
            current_value="active",
            recommended_value="active",
            summary="UPower PowerProfiles DBus service is active for Phosh/gsd-power profile switching.",
        )

    def _check_failed_services(self) -> DiagnosticItem:
        rc_s, sys_failed, _ = self.runner(["systemctl", "--failed", "--no-legend", "--plain"], 2.0)
        rc_u, usr_failed, _ = self.runner(["systemctl", "--user", "--failed", "--no-legend", "--plain"], 2.0)
        sys_units = [ln.split()[0] for ln in sys_failed.splitlines() if ln.strip()] if rc_s == 0 else []
        usr_units = [ln.split()[0] for ln in usr_failed.splitlines() if ln.strip()] if rc_u == 0 else []
        if sys_units or usr_units:
            need_root = bool(sys_units)
            cmd = (
                f"systemctl reset-failed {' '.join(sys_units)}" if need_root
                else f"systemctl --user reset-failed {' '.join(usr_units)}"
            )
            return DiagnosticItem(
                id="failed_services",
                category="services",
                title="Failed Systemd Units Detected",
                status="warn",
                current_value=f"system={sys_units or 'none'}, user={usr_units or 'none'}",
                recommended_value="0 failed units",
                summary="One or more systemd services entered a failed state.",
                fix_available=True,
                requires_root=need_root,
                fix_label="Reset Failed Units",
                fix_command=cmd,
            )
        return DiagnosticItem(
            id="failed_services",
            category="services",
            title="Systemd Service Health",
            status="ok",
            current_value="0 failed system/user units",
            recommended_value="0 failed",
            summary="No failed system or user services.",
        )

    def _check_crash_logs(self) -> DiagnosticItem:
        cache_base = Path(os.environ.get("XDG_CACHE_HOME", str(self.home_dir / ".cache")))
        found: List[Path] = []
        for app_dir in ("pinecamera", "pineide", "pinedoctor"):
            log_p = cache_base / app_dir / "crash.log"
            if log_p.exists() and log_p.stat().st_size > 120:
                txt = _read_text(log_p)
                if any(tok in txt for tok in ("Traceback", "Fatal Python error", "Segmentation fault", "Aborted")):
                    found.append(log_p)
        if found:
            files_arg = " ".join(f'"{p}"' for p in found)
            return DiagnosticItem(
                id="app_crash_logs",
                category="services",
                title="Recorded App Crash Traces Found",
                status="warn",
                current_value=", ".join(str(p.parent.name) for p in found),
                recommended_value="0 unhandled crash logs",
                summary="Native signal or traceback logs recorded in ~/.cache/*/crash.log.",
                details=f"Inspect or archive: {', '.join(str(p) for p in found)}",
                fix_available=True,
                requires_root=False,
                fix_label="Archive & Clear Logs",
                fix_command=f"for f in {files_arg}; do mv \"$f\" \"$f.old\"; done",
            )
        return DiagnosticItem(
            id="app_crash_logs",
            category="services",
            title="App Crash Logs",
            status="ok",
            current_value="No unhandled crash logs",
            recommended_value="Clean",
            summary="No recent unhandled app crash traces recorded in ~/.cache/*/crash.log.",
        )

    def _check_camera_gps_permissions(self) -> DiagnosticItem:
        cam_conf = self.etc_root / "geoclue" / "conf.d" / "pinecamera.conf"
        nav_conf = self.etc_root / "geoclue" / "conf.d" / "pinenav.conf"
        gps_rule = self.etc_root / "polkit-1" / "rules.d" / "50-pinenav-gps.rules"
        rc_pw, pw_out, _ = self.runner(["pw-dump"], 2.5)
        has_cams = rc_pw == 0 and ("Video/Source" in pw_out)
        missing = []
        if _safe_exists(cam_conf) is False:
            missing.append("pinecamera GeoClue conf")
        if _safe_exists(nav_conf) is False:
            missing.append("pinenav GeoClue conf")
        if not has_cams:
            missing.append("PipeWire Video/Source cameras")
        if missing:
            return DiagnosticItem(
                id="camera_gps_permissions",
                category="services",
                title="Camera / GPS Permissions Check",
                status="warn" if not has_cams else "info",
                current_value=", ".join(missing),
                recommended_value="PipeWire cameras + GeoClue confs",
                summary=f"Attention needed: {', '.join(missing)}.",
                details="Run /home/mobian/pinephonepro-apps/install.sh if permissions/confs are missing.",
            )
        gps_rule_state = _safe_exists(gps_rule)
        polkit_note = "checked" if gps_rule_state is True else ("protected" if gps_rule_state is None else "missing")
        return DiagnosticItem(
            id="camera_gps_permissions",
            category="services",
            title="Camera & Hardware GPS Access",
            status="ok",
            current_value=f"PipeWire cameras active; GeoClue OK (polkit {polkit_note})",
            recommended_value="PipeWire + GeoClue configured",
            summary="PipeWire camera sources and GeoClue configurations are in place.",
        )

    def _check_oneplus6_speaker_audio(self) -> DiagnosticItem:
        rc, out, _ = self.runner(["pactl", "list", "sinks", "short"], 2.5)
        has_speaker = rc == 0 and ("Speaker" in out or "HiFi__Speaker" in out)
        fix_script = self.patches_dir / "fix-oneplus6-audio.sh"
        if not has_speaker:
            cmd = (
                f"{fix_script} && "
                "su - mobian -c 'XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart pipewire pipewire-pulse wireplumber'"
            ) if fix_script.exists() else ""
            return DiagnosticItem(
                id="oneplus6_speaker_audio",
                category="services",
                title="OnePlus 6 Loudspeaker Profile Missing",
                status="warn",
                current_value="Speaker sink absent (stuck on Voice Call / Earpiece)",
                recommended_value="HiFi profile active (Speaker + Headphones + Mic1)",
                summary="PipeWire rejected HiFi due to kernel 6.12.117+ SLIMBUS_1_TX/2_TX Q6AFE error (-22).",
                details="Applies patches/fix-oneplus6-audio.sh to keep Speaker, Headphones, and Bottom Mic active.",
                fix_available=bool(cmd),
                requires_root=True,
                fix_label="Restore Speaker Profile",
                fix_command=cmd,
            )
        return DiagnosticItem(
            id="oneplus6_speaker_audio",
            category="services",
            title="OnePlus 6 Speaker & HiFi Audio",
            status="ok",
            current_value="HiFi Speaker sink active",
            recommended_value="HiFi Speaker sink active",
            summary="PipeWire HiFi loudspeaker, headphones, and bottom microphone sinks are active.",
        )

    def _check_heavy_processes(self) -> DiagnosticItem:
        heavy: List[str] = []
        for statm in self.proc_root.glob("[0-9]*/statm"):
            pid_str = statm.parent.name
            if pid_str == str(os.getpid()):
                continue
            parts = _read_text(statm).split()
            if len(parts) < 2:
                continue
            try:
                rss_mb = (int(parts[1]) * 4096) // (1024 * 1024)
            except ValueError:
                continue
            if rss_mb >= 450:
                comm = _read_text(statm.parent / "comm", "proc")
                heavy.append(f"{comm}({rss_mb}MiB)")
        if heavy:
            return DiagnosticItem(
                id="heavy_processes",
                category="memory",
                title="High-Memory Background Processes",
                status="warn",
                current_value=", ".join(heavy[:4]),
                recommended_value="< 450 MiB per app on 4 GB phone",
                summary="Large RSS process(es) active; monitor RAM pressure to avoid OOM/battery drain.",
            )
        return DiagnosticItem(
            id="heavy_processes",
            category="memory",
            title="Process Memory Footprint",
            status="ok",
            current_value="No process >= 450 MiB RSS",
            recommended_value="< 450 MiB",
            summary="Running user/system processes are within normal memory bounds.",
        )

    def _check_thp_mglru(self) -> DiagnosticItem:
        thp_p = self.sys_root / "kernel" / "mm" / "transparent_hugepage" / "enabled"
        defrag_p = self.sys_root / "kernel" / "mm" / "transparent_hugepage" / "defrag"
        lru_p = self.sys_root / "kernel" / "mm" / "lru_gen" / "enabled"
        conf = self.etc_root / "tmpfiles.d" / "pinephonepro-kernel-mm.conf"

        thp_val = _parse_bracketed_option(_read_text(thp_p, ""))
        defrag_val = _parse_bracketed_option(_read_text(defrag_p, ""))
        lru_raw = _read_text(lru_p, "")
        lru_int = _read_int(lru_p, -1) if lru_raw else -1

        thp_needs = thp_p.exists() and thp_val == "always"
        # RK3399 (ARMv8.0) has no HW access-flag support, so only 0x0001 is
        # achievable; 'y' enables every feature this kernel/CPU supports.
        lru_needs = lru_p.exists() and lru_int == 0
        conf_needs = thp_p.exists() and not conf.exists()

        if thp_needs or lru_needs or conf_needs:
            lines: List[str] = []
            if thp_p.exists():
                lines.append("w /sys/kernel/mm/transparent_hugepage/enabled - - - - madvise")
            if defrag_p.exists():
                lines.append("w /sys/kernel/mm/transparent_hugepage/defrag - - - - defer+madvise")
            if lru_p.exists():
                lines.append("w /sys/kernel/mm/lru_gen/enabled - - - - y")
            body = "\\n".join(lines) + "\\n"
            cmd = (
                f"printf '{body}' > /etc/tmpfiles.d/pinephonepro-kernel-mm.conf "
                "&& systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-kernel-mm.conf"
            )
            cur = f"THP={thp_val or 'n/a'} (defrag={defrag_val or 'n/a'}), MGLRU={lru_raw or 'n/a'}, conf={'yes' if conf.exists() else 'no'}"
            return DiagnosticItem(
                id="kernel_thp_mglru",
                category="kernel",
                title="THP & Multi-Gen LRU Kernel MM",
                status="info",
                current_value=cur,
                recommended_value="THP=madvise (defer+madvise), MGLRU enabled",
                summary="Switch THP from [always] to madvise and keep MGLRU enabled for 4 GB RAM + ZRAM.",
                details="Prevents 2 MiB anonymous bloat, khugepaged wakeups, and poor ZRAM compression on 4 GB RAM.",
                fix_available=bool(lines),
                requires_root=True,
                fix_label="Tune THP & MGLRU",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="kernel_thp_mglru",
            category="kernel",
            title="THP & Multi-Gen LRU Kernel MM",
            status="ok",
            current_value=f"THP={thp_val or 'n/a'}, MGLRU={lru_raw or 'n/a'}",
            recommended_value="THP=madvise, MGLRU enabled",
            summary="Transparent Huge Pages (madvise) and MGLRU are persisted.",
        )

    def _check_vm_writeback_watermark(self) -> DiagnosticItem:
        vm_dir = self.proc_root / "sys" / "vm"
        wb_p = vm_dir / "watermark_boost_factor"
        dwb_p = vm_dir / "dirty_writeback_centisecs"
        dexp_p = vm_dir / "dirty_expire_centisecs"
        zram_alg = _parse_bracketed_option(_read_text(self.sys_root / "block" / "zram0" / "comp_algorithm", ""))
        conf = self.etc_root / "sysctl.d" / "99-pinephonepro-kernel-opt.conf"

        wb_int = _read_int(wb_p, -1)
        dwb_int = _read_int(dwb_p, -1)
        dexp_int = _read_int(dexp_p, -1)

        needs_opt = (wb_int > 0) or (0 < dwb_int < 1000) or (wb_p.exists() and not conf.exists())
        zram_note = f"ZRAM comp_algorithm={zram_alg or 'n/a'} (lz4=lowest latency/battery; zstd=~35% higher compression ratio)."
        if needs_opt:
            cmd = (
                "printf 'vm.watermark_boost_factor = 0\\n"
                "vm.watermark_scale_factor = 125\\n"
                "vm.dirty_writeback_centisecs = 1500\\n"
                "vm.dirty_expire_centisecs = 3000\\n' "
                "> /etc/sysctl.d/99-pinephonepro-kernel-opt.conf && sysctl --system"
            )
            return DiagnosticItem(
                id="kernel_vm_writeback",
                category="kernel",
                title="VM Watermark & Dirty Writeback",
                status="info",
                current_value=(
                    f"watermark_boost={wb_int if wb_int >= 0 else 'n/a'}, "
                    f"dirty_writeback={dwb_int if dwb_int >= 0 else 'n/a'}cs, "
                    f"conf={'yes' if conf.exists() else 'no'}"
                ),
                recommended_value="watermark_boost=0, watermark_scale=125, dirty_writeback=1500cs (15s)",
                summary="Disable watermark_boost kswapd storms and raise eMMC dirty writeback to 15 s for speed & battery.",
                details=zram_note,
                fix_available=True,
                requires_root=True,
                fix_label="Tune VM Writeback",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="kernel_vm_writeback",
            category="kernel",
            title="VM Watermark & Dirty Writeback",
            status="ok",
            current_value=f"watermark_boost={wb_int}, dirty_writeback={dwb_int}cs, dirty_expire={dexp_int}cs",
            recommended_value="watermark_boost=0, dirty_writeback=1500cs",
            summary="VM reclaim boost is disabled and dirty writeback batching is active.",
            details=zram_note,
        )

    def _check_mmc_io_scheduler(self) -> DiagnosticItem:
        block_root = self.sys_root / "block"
        devs: List[tuple[str, str, str, int]] = []
        is_ufs = False
        if block_root.is_dir():
            for blk in sorted(block_root.iterdir()):
                if not re.match(r"^mmcblk\d+$", blk.name):
                    continue
                raw_sched = _read_text(blk / "queue" / "scheduler", "")
                active_sched = _parse_bracketed_option(raw_sched)
                ra_kb = _read_int(blk / "queue" / "read_ahead_kb", 0)
                devs.append((blk.name, active_sched, raw_sched, ra_kb))
            if not devs and self.is_sdm845:
                # OnePlus 6 uses UFS flash storage (/dev/sda)
                sda = block_root / "sda"
                if sda.is_dir():
                    is_ufs = True
                    raw_sched = _read_text(sda / "queue" / "scheduler", "")
                    active_sched = _parse_bracketed_option(raw_sched)
                    ra_kb = _read_int(sda / "queue" / "read_ahead_kb", 0)
                    devs.append(("sda", active_sched, raw_sched, ra_kb))

        root_opts = ""
        for line in _read_text(self.proc_root / "mounts").splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[1] == "/":
                root_opts = parts[3]
                break

        udev_rule = self.etc_root / "udev" / "rules.d" / "60-pinephonepro-mmc-io.rules"
        needs_opt = any(
            ((sched != "none" and "none" in raw) or (0 <= ra < 256))
            for _, sched, raw, ra in devs
        ) or (bool(devs) and not udev_rule.exists())

        root_note = (
            "Root '/' mounts with relatime; adding 'noatime' in /etc/fstab avoids metadata writes on reads."
            if "relatime" in root_opts
            else (f"Root mount options: {root_opts}." if root_opts else "Check /etc/fstab for noatime on flash rootfs.")
        )
        dev_summary = ", ".join(f"{n}:{s or '?'}({ra}K)" for n, s, _, ra in devs) if devs else "no flash block devices"
        title = "UFS Flash I/O Scheduler" if is_ufs else "eMMC & SD Flash I/O Scheduler"
        if needs_opt:
            if is_ufs:
                cmd = (
                    "printf 'ACTION==\"add|change\", KERNEL==\"sda\", "
                    "ATTR{queue/scheduler}=\"none\", ATTR{queue/read_ahead_kb}=\"256\"\\n' "
                    "> /etc/udev/rules.d/60-pinephonepro-mmc-io.rules && "
                    "echo 256 > /sys/block/sda/queue/read_ahead_kb 2>/dev/null || true; "
                    "udevadm control --reload-rules"
                )
            else:
                cmd = (
                    "printf 'ACTION==\"add|change\", KERNEL==\"mmcblk[0-9]\", "
                    "ATTR{queue/scheduler}=\"none\", ATTR{queue/read_ahead_kb}=\"256\"\\n' "
                    "> /etc/udev/rules.d/60-pinephonepro-mmc-io.rules && "
                    "for q in /sys/block/mmcblk[0-9]/queue; do "
                    "[ -w \"$q/scheduler\" ] && echo none > \"$q/scheduler\" 2>/dev/null || true; "
                    "[ -w \"$q/read_ahead_kb\" ] && echo 256 > \"$q/read_ahead_kb\" 2>/dev/null || true; "
                    "done && udevadm control --reload-rules"
                )
            return DiagnosticItem(
                id="kernel_mmc_io",
                category="kernel",
                title=title,
                status="info",
                current_value=f"{dev_summary}; udev={'yes' if udev_rule.exists() else 'no'}",
                recommended_value="scheduler=none, read_ahead_kb=256",
                summary="Keep flash storage on 'none' scheduler and raise read-ahead to 256 KiB for faster app launches.",
                details=root_note,
                fix_available=True,
                requires_root=True,
                fix_label="Tune Flash I/O",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="kernel_mmc_io",
            category="kernel",
            title=title,
            status="ok",
            current_value=dev_summary,
            recommended_value="scheduler=none, read_ahead_kb=256",
            summary="Flash storage uses zero-overhead 'none' scheduling with 256 KiB read-ahead.",
            details=root_note,
        )

    def _check_sensor_irq_polling(self) -> DiagnosticItem:
        iio_root = self.sys_root / "bus" / "iio" / "devices"
        sensors: List[tuple[str, str, float, Path]] = []
        if iio_root.is_dir():
            for dev in sorted(iio_root.glob("iio:device*")):
                name = _read_text(dev / "name")
                if name in ("mpu6500", "mpu6050", "inv_mpu"):
                    raw_f = _read_text(dev / "sampling_frequency", "")
                    try:
                        freq = float(raw_f)
                    except ValueError:
                        freq = 0.0
                    sensors.append((dev.name, name, freq, dev / "sampling_frequency"))

        udev_rule = self.etc_root / "udev" / "rules.d" / "60-pinephonepro-sensors.rules"
        needs_opt = bool(sensors) and (any(freq > 20.0 for _, _, freq, _ in sensors) or not udev_rule.exists())
        sensor_desc = ", ".join(f"{name}({dev}:{freq:g}Hz)" for dev, name, freq, _ in sensors) if sensors else "none detected"

        if needs_opt:
            cmd = (
                "printf 'ACTION==\"add|change\", SUBSYSTEM==\"iio\", ATTR{name}==\"mpu6500|mpu6050|inv_mpu\", "
                "ATTR{sampling_frequency}=\"20\"\\n' "
                "> /etc/udev/rules.d/60-pinephonepro-sensors.rules && "
                "for d in /sys/bus/iio/devices/iio:device*; do "
                "n=$(cat \"$d/name\" 2>/dev/null); "
                "case \"$n\" in mpu6500|mpu6050|inv_mpu) echo 20 > \"$d/sampling_frequency\" 2>/dev/null || true;; esac; "
                "done && udevadm control --reload-rules"
            )
            return DiagnosticItem(
                id="kernel_sensor_irq",
                category="kernel",
                title="IMU Sensor Interrupt Rate (MPU6500)",
                status="info",
                current_value=f"{sensor_desc}; udev={'yes' if udev_rule.exists() else 'no'}",
                recommended_value="20 Hz persisted via udev",
                summary="Lowering MPU6500 rate from 50 Hz (~38k IRQs/80m) to 20 Hz cuts idle wakeups by 60%.",
                details="20 Hz remains responsive for Phosh screen rotation while reducing continuous IIO interrupts.",
                fix_available=True,
                requires_root=True,
                fix_label="Lower Sensor IRQ Rate",
                fix_command=cmd,
                is_optimization=True,
            )
        return DiagnosticItem(
            id="kernel_sensor_irq",
            category="kernel",
            title="IMU Sensor Interrupt Rate (MPU6500)",
            status="ok",
            current_value=sensor_desc,
            recommended_value="<= 20 Hz",
            summary="IMU accelerometer/gyro sampling rate is tuned for low idle interrupt wakeups.",
        )

    # BCM43455 (AW-CM256SM) is a shared Wi-Fi/BT die. The Raspberry Pi BT patch
    # shipped by Debian's bluez-firmware reconfigures it for the Pi board and
    # leaves brcmfmac's SDIO side unresponsive (-110 timeouts, wlan0 'unavailable').
    _WIFI_BT_FIX_CMD = (
        "dpkg-divert --local --rename "
        "--divert /usr/lib/firmware/brcm/BCM4345C0.hcd.rpi-disabled "
        "--add /usr/lib/firmware/brcm/BCM4345C0.hcd; "
        "echo serial0-0 > /sys/bus/serial/drivers/hci_uart_bcm/unbind; "
        "echo fe310000.mmc > /sys/bus/platform/drivers/dwmmc_rockchip/unbind; sleep 3; "
        "echo fe310000.mmc > /sys/bus/platform/drivers/dwmmc_rockchip/bind; sleep 8; "
        "echo serial0-0 > /sys/bus/serial/drivers/hci_uart_bcm/bind"
    )

    def _check_wifi_bt_firmware(self) -> DiagnosticItem:
        operstate = _read_text(self.sys_root / "class" / "net" / "wlan0" / "operstate", "missing")
        drv_link = self.sys_root / "class" / "net" / "wlan0" / "device" / "driver"
        if drv_link.exists():
            try:
                drv = drv_link.resolve().name
            except OSError:
                drv = ""
            if drv and "brcm" not in drv:
                return DiagnosticItem(
                    id="wifi_bt_firmware",
                    category="kernel",
                    title="Wi-Fi/BT Firmware (Qualcomm WCN3990)",
                    status="ok",
                    current_value=f"driver={drv}, wlan0={operstate}",
                    summary=f"Non-Broadcom Wi-Fi driver ({drv}) active; BCM43455 check not applicable.",
                )
        hcd = self.firmware_root / "brcm" / "BCM4345C0.hcd"
        rpi_patch = False
        try:
            if hcd.is_file():
                rpi_patch = b"Raspberry" in hcd.read_bytes()
        except OSError:
            pass

        if rpi_patch:
            return DiagnosticItem(
                id="wifi_bt_firmware",
                category="kernel",
                title="Raspberry Pi BT Patch Breaks Wi-Fi",
                status="error",
                current_value=f"{hcd} (Raspberry Pi 3+ patch), wlan0={operstate}",
                recommended_value="no BCM4345C0.hcd (BT runs on ROM firmware)",
                summary=(
                    "bluez-firmware installed a Raspberry Pi Bluetooth patch for the shared "
                    "BCM43455 chip; once it loads, the Wi-Fi firmware stops responding."
                ),
                details=(
                    "dmesg shows 'brcmf_sdio_bus_rxctl: resumed on timeout' / -110 errors. "
                    "The fix diverts the file (survives package upgrades) and power-cycles the chip."
                ),
                fix_available=True,
                requires_root=True,
                fix_label="Disable Pi BT Patch & Reset Wi-Fi",
                fix_command=self._WIFI_BT_FIX_CMD,
            )
        return DiagnosticItem(
            id="wifi_bt_firmware",
            category="kernel",
            title="Wi-Fi/BT Firmware",
            status="ok",
            current_value=f"no foreign BT patch, wlan0={operstate}",
            summary="No conflicting Bluetooth patch firmware for the BCM43455 combo chip.",
        )

    def _check_wifi_tcp_modules(self) -> DiagnosticItem:
        rc_iw, iw_out, _ = self.runner(["iw", "dev", "wlan0", "get", "power_save"], 2.0)
        if rc_iw != 0 and not iw_out and Path("/sbin/iw").exists():
            rc_iw, iw_out, _ = self.runner(["/sbin/iw", "dev", "wlan0", "get", "power_save"], 2.0)

        ps_state = "unknown"
        if "power save: on" in iw_out.lower():
            ps_state = "on"
        elif "power save: off" in iw_out.lower():
            ps_state = "off"

        net_ipv4 = self.proc_root / "sys" / "net" / "ipv4"
        tcp_cc = _read_text(net_ipv4 / "tcp_congestion_control", "cubic")
        tcp_avail = _read_text(net_ipv4 / "tcp_available_congestion_control", "reno cubic").split()
        qdisc = _read_text(self.proc_root / "sys" / "net" / "core" / "default_qdisc", "fq_codel")

        loaded_mods = {
            line.split()[0]
            for line in _read_text(self.proc_root / "modules").splitlines()
            if line.strip()
        }
        optional_mods = [m for m in ("joydev", "usb_f_ecm", "bnep", "rfcomm") if m in loaded_mods]

        udc_states: List[str] = []
        udc_root = self.sys_root / "class" / "udc"
        if udc_root.is_dir():
            for udc in sorted(udc_root.iterdir()):
                st = _read_text(udc / "state", "")
                if st:
                    udc_states.append(f"{udc.name}={st}")

        extras: List[str] = []
        if "bbr" not in tcp_avail:
            extras.append("CONFIG_TCP_CONG_BBR missing in kernel (only reno/cubic available)")
        if optional_mods:
            extras.append(f"idle modules loaded: {', '.join(optional_mods)}")
        if udc_states:
            extras.append(f"UDC: {', '.join(udc_states)}")

        wifi_drv = self._wifi_driver_name()
        if ps_state == "off":
            return DiagnosticItem(
                id="kernel_wifi_tcp",
                category="kernel",
                title=f"Wi-Fi Power Save Off ({wifi_drv})",
                status="warn",
                current_value=f"wlan0 power_save=off, tcp={tcp_cc} ({qdisc})",
                recommended_value="wlan0 power_save=on",
                summary="Wi-Fi power saving is disabled on wlan0, increasing standby battery drain.",
                details="; ".join(extras),
                fix_available=True,
                requires_root=True,
                fix_label="Enable Wi-Fi Power Save",
                fix_command="iw dev wlan0 set power_save on",
                is_optimization=True,
            )

        if "bbr" in tcp_avail and tcp_cc != "bbr":
            cmd = (
                "printf 'net.core.default_qdisc = fq_codel\\n"
                "net.ipv4.tcp_congestion_control = bbr\\n' "
                "> /etc/sysctl.d/99-pinephonepro-net.conf && sysctl --system"
            )
            return DiagnosticItem(
                id="kernel_wifi_tcp",
                category="kernel",
                title="Enable TCP BBR Congestion Control",
                status="info",
                current_value=f"wlan0 power_save={ps_state}, tcp={tcp_cc} (bbr available)",
                recommended_value="tcp_congestion_control=bbr + fq_codel",
                summary="BBR reduces latency and improves throughput on 4G LTE links with packet loss.",
                details="; ".join(extras),
                fix_available=True,
                requires_root=True,
                fix_label="Enable TCP BBR",
                fix_command=cmd,
                is_optimization=True,
            )

        return DiagnosticItem(
            id="kernel_wifi_tcp",
            category="kernel",
            title="Wi-Fi Power Save & Network Stack",
            status="ok",
            current_value=f"wlan0 power_save={ps_state}, tcp={tcp_cc} ({qdisc})",
            recommended_value="wlan0 power_save=on, fq_codel + bbr (if built)",
            summary=f"{wifi_drv} Wi-Fi power saving and fq_codel queuing are active.",
            details="; ".join(extras),
        )

    def _check_kernel_driver_roadmap(self) -> DiagnosticItem:
        if self.is_sdm845:
            return DiagnosticItem(
                id="kernel_driver_roadmap",
                category="kernel",
                title="OnePlus 6 (SDM845) Platform Advisories",
                status="info",
                current_value="SDM845 mainline Mobian advisories",
                recommended_value="Keep Mobian sdm845 kernel updated",
                summary=(
                    "1) Native s2idle PSCI/RPMh suspend handles standby power; "
                    "2) Add noatime to '/' in /etc/fstab for UFS longevity; "
                    "3) Qualcomm CAMSS + libcamera exposes rear IMX519/IMX376 & front IMX371; "
                    "4) Venus V4L2 handles hardware H.264/VP9 decode."
                ),
                details=(
                    "ZRAM uses lzo-rle/lz4 with 6 GB RAM. Integrated SDM845 modem uses qrtr-ns/pd-mapper/rmtfs/tqftpserv."
                ),
            )
        return DiagnosticItem(
            id="kernel_driver_roadmap",
            category="kernel",
            title="Kernel & Driver Build-Time Roadmap",
            status="info",
            current_value="Source/fstab advisories (5 items)",
            recommended_value="See docs/KERNEL_DRIVER_REVIEW.md",
            summary=(
                "1) Refine dwc3_core.patch with !dwc->connected / pullup guard; "
                "2) Re-enable gated OCV & CHARGE_FINISH in rk818_battery.patch; "
                "3) Enable CONFIG_TCP_CONG_BBR + kyber in next kernel build; "
                "4) Add noatime to '/' in /etc/fstab; "
                "5) Keep RK3399S 1.0/1.5 GHz OPP cap & EG25-G USB control=on for stability."
            ),
            details=(
                "Note: ZRAM uses lz4 (fastest wakeup/battery) while zstd trades higher CPU for ~35% more effective RAM. "
                "Disabling unused USB gadget g1 (usb-tethering) removes unnecessary dwc3 activity on battery."
            ),
        )

    # ------------------------------------------------------------------
    # Fix Executor
    # ------------------------------------------------------------------
    def apply_fix(self, item: DiagnosticItem, sudo: SudoSession) -> Tuple[bool, str]:
        """Execute a single diagnostic item's fix safely in user space or via SudoSession."""
        if not item.fix_available or not item.fix_command:
            return False, "No automated fix available for this item."
        rc, out = sudo.run_command(item.fix_command, use_sudo=item.requires_root, timeout=90.0)
        if rc == 0:
            return True, out or f"Applied fix for {item.title}."
        return False, out or f"Fix failed with exit code {rc}."

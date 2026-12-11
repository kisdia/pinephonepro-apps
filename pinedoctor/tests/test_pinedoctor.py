"""Unit and headless Wayland GTK4 integration tests for PineDoctor."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pinedoctor.checks import (
    DiagnosticItem,
    SystemDiagnostics,
    compute_health_score,
    export_report_markdown,
)
from pinedoctor.sudo_manager import SudoSession


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_mock_fs(root: Path, *, healthy: bool) -> tuple[Path, Path, Path, Path, Path, Path, Path]:
    sys_r = root / "sys"
    etc_r = root / "etc"
    proc_r = root / "proc"
    home_r = root / "home"
    patches_r = root / "patches"
    usr_r = root / "usr"
    fw_r = usr_r / "lib" / "firmware"
    (fw_r / "brcm").mkdir(parents=True, exist_ok=True)

    # Battery & mem_sleep
    bat = sys_r / "class" / "power_supply" / "rk818-battery"
    _write(bat / "type", "Battery\n")
    _write(bat / "status", "Charging\n" if healthy else "Discharging\n")
    _write(bat / "capacity", "82\n" if healthy else "35\n")
    _write(bat / "voltage_now", "4050000\n" if healthy else "3520000\n")
    _write(bat / "current_now", "450000\n" if healthy else "-1200000\n")
    _write(bat / "temp", "250\n" if healthy else "440\n")
    _write(bat / "charge_full", "2900000\n")
    _write(bat / "charge_full_design", "3000000\n")
    _write(sys_r / "power" / "mem_sleep", "s2idle [deep]\n" if healthy else "[s2idle] deep\n")

    # EG25 USB device
    usb = sys_r / "bus" / "usb" / "devices" / "3-1"
    _write(usb / "idVendor", "2c7c\n")
    _write(usb / "idProduct", "0125\n")
    _write(usb / "power" / "control", "on\n" if healthy else "auto\n")
    _write(usb / "power" / "persist", "1\n" if healthy else "0\n")
    _write(usb / "power" / "autosuspend_delay_ms", "-1\n" if healthy else "3000\n")

    # CPU, GPU Devfreq & Thermals
    _write(sys_r / "devices" / "system" / "cpu" / "cpufreq" / "policy0" / "scaling_governor", "schedutil\n" if healthy else "ondemand\n")
    _write(sys_r / "devices" / "system" / "cpu" / "cpufreq" / "policy0" / "schedutil" / "rate_limit_us", "10000\n" if healthy else "2000\n")
    _write(sys_r / "devices" / "system" / "cpu" / "cpufreq" / "policy4" / "scaling_governor", "schedutil\n" if healthy else "ondemand\n")
    _write(sys_r / "devices" / "system" / "cpu" / "cpufreq" / "policy4" / "schedutil" / "rate_limit_us", "5000\n" if healthy else "2000\n")
    _write(sys_r / "class" / "devfreq" / "ff9a0000.gpu" / "polling_interval", "100\n" if healthy else "50\n")
    for idx, (zt, temp, policy) in enumerate(
        [
            ("rk818-battery", 25000, "power_allocator" if healthy else "step_wise"),
            ("cpu-thermal", 48000 if healthy else 74000, "power_allocator" if healthy else "step_wise"),
            ("gpu-thermal", 46000, "power_allocator" if healthy else "step_wise"),
        ]
    ):
        _write(sys_r / "class" / "thermal" / f"thermal_zone{idx}" / "type", f"{zt}\n")
        _write(sys_r / "class" / "thermal" / f"thermal_zone{idx}" / "temp", f"{temp}\n")
        _write(sys_r / "class" / "thermal" / f"thermal_zone{idx}" / "policy", f"{policy}\n")

    # procfs
    _write(proc_r / "uptime", "3600.0 7200.0\n")
    _write(proc_r / "loadavg", "0.42 0.35 0.30 1/200 1234\n")
    _write(proc_r / "meminfo", "MemTotal: 4000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 2800000 kB\nSwapFree: 2700000 kB\n")
    _write(proc_r / "swaps", "Filename\tType\n/dev/zram0\tpartition\n" if healthy else "Filename\tType\n")
    _write(proc_r / "sys" / "vm" / "swappiness", "100\n" if healthy else "60\n")
    _write(proc_r / "sys" / "vm" / "vfs_cache_pressure", "50\n" if healthy else "100\n")
    _write(proc_r / "sys" / "vm" / "watermark_boost_factor", "0\n" if healthy else "15000\n")
    _write(proc_r / "sys" / "vm" / "dirty_writeback_centisecs", "1500\n" if healthy else "500\n")
    _write(proc_r / "sys" / "vm" / "dirty_expire_centisecs", "3000\n")
    _write(proc_r / "sys" / "net" / "ipv4" / "tcp_congestion_control", "cubic\n")
    _write(proc_r / "sys" / "net" / "ipv4" / "tcp_available_congestion_control", "reno cubic\n")
    _write(proc_r / "sys" / "net" / "core" / "default_qdisc", "fq_codel\n")
    _write(proc_r / "mounts", "/dev/mmcblk2p2 / ext4 rw,noatime 0 0\n" if healthy else "/dev/mmcblk2p2 / ext4 rw,relatime 0 0\n")
    _write(proc_r / "modules", "brcmfmac 100 0 - Live 0x0\n" if healthy else "brcmfmac 100 0 - Live 0x0\njoydev 10 0 - Live 0x0\n")
    _write(sys_r / "kernel" / "mm" / "lru_gen" / "min_ttl_ms", "1000\n")
    _write(sys_r / "kernel" / "mm" / "lru_gen" / "enabled", "0x0007\n" if healthy else "0x0001\n")
    _write(sys_r / "kernel" / "mm" / "transparent_hugepage" / "enabled", "always [madvise] never\n" if healthy else "[always] madvise never\n")
    _write(sys_r / "kernel" / "mm" / "transparent_hugepage" / "defrag", "always defer [defer+madvise] madvise never\n" if healthy else "always defer defer+madvise [madvise] never\n")
    _write(sys_r / "block" / "zram0" / "comp_algorithm", "[lz4] lz4hc zstd deflate\n")
    _write(sys_r / "block" / "mmcblk2" / "queue" / "scheduler", "[none] mq-deadline\n" if healthy else "none [mq-deadline]\n")
    _write(sys_r / "block" / "mmcblk2" / "queue" / "read_ahead_kb", "256\n" if healthy else "128\n")
    _write(sys_r / "bus" / "iio" / "devices" / "iio:device3" / "name", "mpu6500\n")
    _write(sys_r / "bus" / "iio" / "devices" / "iio:device3" / "sampling_frequency", "20\n" if healthy else "50\n")

    # patches & home
    _write(patches_r / "rk818_battery.patch", "patch\n")
    _write(patches_r / "dwc3_core.patch", "patch\n")
    _write(patches_r / "fix-eg25-modem.sh", "#!/bin/sh\n")

    if healthy:
        hook_p = usr_r / "lib" / "systemd" / "system-sleep" / "50-pinephone-brcmfmac.sh"
        _write(hook_p, "#!/bin/sh\nmodprobe -r brcmfmac_wcc brcmfmac\n")
        os.chmod(hook_p, 0o755)
        _write(etc_r / "systemd" / "sleep.conf.d" / "10-pinedoctor-sleep.conf", "[Sleep]\nMemorySleepMode=deep\n")
        _write(etc_r / "udev" / "rules.d" / "81-modem-eg25-ppp.rules", "# rule\n")
        _write(etc_r / "udev" / "rules.d" / "60-pinephonepro-mmc-io.rules", "# mmc\n")
        _write(etc_r / "udev" / "rules.d" / "60-pinephonepro-sensors.rules", "# sensors\n")
        _write(etc_r / "systemd" / "system" / "eg25-manager.service.d" / "restart.conf", "[Service]\n")
        _write(etc_r / "tmpfiles.d" / "cpufreq-schedutil.conf", "w\n")
        _write(etc_r / "tmpfiles.d" / "pinephonepro-thermal-vm.conf", "w\n")
        _write(etc_r / "tmpfiles.d" / "pinephonepro-kernel-mm.conf", "w\n")
        _write(etc_r / "sysctl.d" / "99-pinephonepro-zram.conf", "vm.swappiness=100\n")
        _write(etc_r / "sysctl.d" / "99-pinephonepro-kernel-opt.conf", "vm.watermark_boost_factor=0\n")
        _write(etc_r / "default" / "earlyoom", 'EARLYOOM_ARGS="--avoid phosh|ModemManager"\n')
        _write(etc_r / "systemd" / "journald.conf.d" / "50-size.conf", "SystemMaxUse=100M\n")
        _write(etc_r / "geoclue" / "conf.d" / "pinecamera.conf", "[pinecamera]\n")
        _write(etc_r / "geoclue" / "conf.d" / "pinenav.conf", "[pinenav]\n")
        _write(home_r / ".mms" / "modemmanager" / "mms", "CarrierMMSC=http://mms.um.three.co.uk:10021/mmsc\nMMS_APN=3internet\n")
        _write(home_r / ".config" / "autostart" / "org.gnome.Software.desktop", "Hidden=true\n")
    else:
        (fw_r / "brcm" / "BCM4345C0.hcd").write_bytes(b"\x00BCM43455 37.4MHz Raspberry Pi 3+-0190\x00")
        _write(home_r / ".mms" / "modemmanager" / "mms", "CarrierMMSC=http://mms.invalid\nMMS_APN=apn.invalid\n")
        _write(home_r / ".cache" / "pineide" / "crash.log", "Fatal Python error: Segmentation fault\n" + "x" * 150)

    return sys_r, etc_r, proc_r, home_r, patches_r, fw_r, usr_r


class PineDoctorDiagnosticsTests(unittest.TestCase):
    def test_healthy_mock_system_scores_100(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_r, etc_r, proc_r, home_r, patches_r, fw_r, usr_r = _build_mock_fs(Path(tmp), healthy=True)

            def runner(cmd, _timeout=4.0):
                key = " ".join(cmd)
                if key == "uname -r":
                    return 0, "6.18-rockchip", ""
                if "dpkg-query" in key:
                    return 0, "linux-image-6.18-rockchip install ok installed\n", ""
                if key == "gsettings get sm.puri.phosh enable-suspend":
                    return 0, "true", ""
                if key == "nmcli radio wwan":
                    return 0, "enabled", ""
                if key == "mmcli -m any":
                    return 0, "path: /org/freedesktop/ModemManager1/Modem/0\nstate: connected\naccess tech: lte\nsignal quality: 75%\noperator name: 3 UK", ""
                if key == "systemctl is-active eg25-manager":
                    return 0, "active", ""
                if key == "systemctl is-active ModemManager":
                    return 0, "active", ""
                if key == "systemctl --user is-active mmsd-tng":
                    return 0, "active", ""
                if key == "systemctl is-active earlyoom":
                    return 0, "active", ""
                if key == "systemctl is-active power-profiles-daemon":
                    return 0, "active", ""
                if "systemctl --user is-enabled" in key:
                    return 0, "masked", ""
                if "systemctl is-enabled" in key:
                    return 1, "disabled", ""
                if "--failed" in key:
                    return 0, "", ""
                if key == "pw-dump":
                    return 0, '[{"info":{"props":{"media.class":"Video/Source"}}}]', ""
                if "get power_save" in key:
                    return 0, "Power save: on", ""
                return 0, "", ""

            diag = SystemDiagnostics(
                sys_root=sys_r, etc_root=etc_r, proc_root=proc_r, home_dir=home_r,
                patches_dir=patches_r, firmware_root=fw_r, usr_root=usr_r, runner=runner
            )
            snap, items = diag.run_all_diagnostics()
            self.assertEqual(compute_health_score(items), 100)
            self.assertEqual(snap.kernel_release, "6.18-rockchip")
            self.assertFalse(any(i.status in ("warn", "error") for i in items))
            by_id = {i.id: i for i in items}
            self.assertEqual(by_id["kernel_driver_roadmap"].status, "info")
            self.assertFalse(by_id["kernel_driver_roadmap"].fix_available)

    def test_degraded_mock_system_flags_battery_modem_mms_thermal_and_crashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_r, etc_r, proc_r, home_r, patches_r, fw_r, usr_r = _build_mock_fs(Path(tmp), healthy=False)

            def runner(cmd, _timeout=4.0):
                key = " ".join(cmd)
                if key == "uname -r":
                    return 0, "6.12.51-1-rockchip", ""
                if "dpkg-query" in key:
                    return 0, "linux-image-6.18-rockchip install ok installed\nlinux-image-6.12-rockchip install ok installed", ""
                if key == "gsettings get sm.puri.phosh enable-suspend":
                    return 0, "false", ""
                if key == "nmcli radio wwan":
                    return 0, "enabled", ""
                if key == "mmcli -m any":
                    return 1, "", "error: couldn't find modem"
                if key == "systemctl is-active eg25-manager":
                    return 3, "inactive", ""
                if key == "systemctl is-active ModemManager":
                    return 0, "active", ""
                if key == "systemctl --user is-active mmsd-tng":
                    return 3, "inactive", ""
                if key == "systemctl is-active earlyoom":
                    return 3, "inactive", ""
                if key == "systemctl is-active power-profiles-daemon":
                    return 3, "inactive", ""
                if "systemctl --user is-enabled" in key:
                    return 0, "enabled", ""
                if "systemctl is-enabled" in key:
                    return 0, "enabled", ""
                if "systemctl --failed" in key:
                    return 0, "eg25-manager.service loaded failed failed Quectel", ""
                if "systemctl --user --failed" in key:
                    return 0, "", ""
                if key == "pw-dump":
                    return 0, "[]", ""
                if "get power_save" in key:
                    return 0, "Power save: off", ""
                return 0, "", ""

            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(home_r / ".cache")}):
                diag = SystemDiagnostics(
                    sys_root=sys_r, etc_root=etc_r, proc_root=proc_r, home_dir=home_r,
                    patches_dir=patches_r, firmware_root=fw_r, usr_root=usr_r, runner=runner
                )
                snap, items = diag.run_all_diagnostics()

            by_id = {i.id: i for i in items}
            self.assertLess(compute_health_score(items), 40)
            self.assertEqual(by_id["kernel_battery_patch"].status, "warn")
            self.assertEqual(by_id["battery_health"].status, "warn")
            self.assertEqual(by_id["deep_sleep_suspend"].status, "warn")
            self.assertEqual(by_id["wifi_sleep_hook"].status, "info")
            self.assertEqual(by_id["wifi_bt_firmware"].status, "error")
            self.assertEqual(by_id["power_profiles_daemon"].status, "info")
            self.assertEqual(by_id["modem_status"].status, "error")
            self.assertEqual(by_id["modem_usb_power"].status, "warn")
            self.assertEqual(by_id["mms_config"].status, "warn")
            self.assertEqual(by_id["thermal_policy"].status, "warn")
            self.assertEqual(by_id["zram_vm"].status, "warn")
            self.assertEqual(by_id["earlyoom_guard"].status, "warn")
            self.assertEqual(by_id["app_crash_logs"].status, "warn")
            for opt_id in (
                "cpu_governor",
                "kernel_thp_mglru",
                "kernel_vm_writeback",
                "kernel_mmc_io",
                "kernel_sensor_irq",
                "kernel_wifi_tcp",
                "wifi_sleep_hook",
                "wifi_bt_firmware",
                "power_profiles_daemon",
            ):
                self.assertTrue(by_id[opt_id].fix_available, opt_id)
                self.assertTrue(by_id[opt_id].requires_root, opt_id)
            self.assertEqual(by_id["kernel_wifi_tcp"].status, "warn")

            md = export_report_markdown(snap, items)
            self.assertIn("# PinePhone Pro System Diagnostics Report", md)
            self.assertIn("4G Cellular Modem Stopped / Unreachable", md)

    def test_fix_execution_respects_sudo_lock(self) -> None:
        diag = SystemDiagnostics()
        sudo = SudoSession()
        user_item = DiagnosticItem(
            id="u", category="battery", title="User opt", status="info", summary="s",
            fix_available=True, requires_root=False, fix_command="echo user_fix_ran",
        )
        ok, out = diag.apply_fix(user_item, sudo)
        self.assertTrue(ok)
        self.assertIn("user_fix_ran", out)

        root_item = DiagnosticItem(
            id="r", category="modem", title="Root fix", status="warn", summary="s",
            fix_available=True, requires_root=True, fix_command="echo root_fix_ran",
        )
        ok_locked, msg_locked = diag.apply_fix(root_item, sudo)
        self.assertFalse(ok_locked)
        self.assertIn("locked", msg_locked.lower())

        with mock.patch.object(sudo, "run_command", return_value=(0, "mocked root ok")) as mrun:
            ok_unlocked, msg_unlocked = diag.apply_fix(root_item, sudo)
            self.assertTrue(ok_unlocked)
            self.assertEqual(msg_unlocked, "mocked root ok")
            mrun.assert_called_once_with("echo root_fix_ran", use_sudo=True, timeout=90.0)

    def test_live_readonly_smoke_scan_completes_quickly(self) -> None:
        diag = SystemDiagnostics()
        snap, items = diag.run_all_diagnostics()
        self.assertGreaterEqual(len(items), 22)
        self.assertTrue(snap.kernel_release)
        by_id = {i.id: i for i in items}
        for cid in (
            "kernel_battery_patch",
            "modem_usb_power",
            "kernel_thp_mglru",
            "kernel_vm_writeback",
            "kernel_mmc_io",
            "kernel_sensor_irq",
            "kernel_wifi_tcp",
            "kernel_driver_roadmap",
        ):
            self.assertIn(cid, by_id, cid)
        self.assertIn(by_id["mms_config"].status, ("ok", "warn", "info"))

    def test_sleep_mode_switch_deep_and_s2idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_r = root / "sys"
            etc_r = root / "etc"
            _write(sys_r / "power" / "mem_sleep", "s2idle [deep]\n")
            _write(etc_r / "systemd" / "sleep.conf.d" / "10-pinedoctor-sleep.conf", "[Sleep]\nMemorySleepMode=deep\n")
            diag = SystemDiagnostics(
                sys_root=sys_r,
                etc_root=etc_r,
                runner=lambda cmd, _t=4.0: (0, "true", ""),
            )
            self.assertEqual(diag.get_sleep_mode(), ("deep", "deep", "s2idle [deep]"))
            with self.assertRaises(ValueError):
                diag.build_sleep_mode_command("hibernate")

            s2idle_cmd = diag.build_sleep_mode_command("s2idle")
            self.assertIn("MemorySleepMode=s2idle", s2idle_cmd)
            self.assertIn(f"echo s2idle > {sys_r}/power/mem_sleep", s2idle_cmd)

            sudo = SudoSession()
            ok_locked, msg_locked = diag.set_sleep_mode("s2idle", sudo)
            self.assertFalse(ok_locked)
            self.assertIn("locked", msg_locked.lower())

            with mock.patch.object(sudo, "run_command", return_value=(0, "ok")) as mrun:
                ok_s, _ = diag.set_sleep_mode("s2idle", sudo)
                self.assertTrue(ok_s)
                mrun.assert_called_once_with(s2idle_cmd, use_sudo=True, timeout=20.0)

            _write(sys_r / "power" / "mem_sleep", "[s2idle] deep\n")
            _write(etc_r / "systemd" / "sleep.conf.d" / "10-pinedoctor-sleep.conf", "[Sleep]\nMemorySleepMode=s2idle\n")
            self.assertEqual(diag.get_sleep_mode(), ("s2idle", "s2idle", "[s2idle] deep"))
            item = diag._check_deep_sleep_suspend()
            self.assertEqual(item.status, "ok")
            self.assertIn("s2idle", item.title.lower())


@unittest.skipUnless(shutil.which("phoc"), "phoc required for Wayland GTK4 UI integration test")
class PineDoctorHeadlessUITests(unittest.TestCase):
    def test_ui_tabs_filters_root_dialog_and_export_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_home:
            script = """
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.environ["PINEDOCTOR_ROOT"])
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from pinedoctor.ui import PineDoctorApp
from pinedoctor.checks import SystemDiagnostics, TelemetrySnapshot, DiagnosticItem

mock_snap = TelemetrySnapshot(
    timestamp="2026-11-29 17:15:00",
    kernel_release="6.18-rockchip",
    uptime_str="55m",
    load_1m=0.85,
    battery_status="Charging",
    battery_pct=65,
    battery_voltage_mv=3940,
    battery_current_ma=420,
    battery_temp_c=21.0,
    battery_wear_pct=97.0,
    cpu_temp_c=51.0,
    gpu_temp_c=49.0,
    mem_used_mb=1850,
    mem_total_mb=3850,
    mem_avail_mb=2000,
    swap_used_mb=60,
    swap_total_mb=2800,
    root_used_pct=13,
    root_avail_gb=95.0,
    modem_state="connected (Modem/1)",
    modem_tech="lte",
    modem_signal=60,
    modem_operator="3 UK",
    modem_usb_control="auto",
)
mock_items = [
    DiagnosticItem(
        id="modem_usb_power", category="modem", title="EG25 USB Autosuspend",
        status="warn", summary="Autosuspend drops modem", current_value="control=auto",
        recommended_value="control=on", fix_available=True, requires_root=True,
        fix_label="Fix EG25 USB", fix_command="/home/mobian/pinephonepro-apps/patches/fix-eg25-modem.sh",
    ),
    DiagnosticItem(
        id="kernel_battery_patch", category="battery", title="Patched 6.18 Kernel",
        status="ok", summary="Battery/suspend patches active", current_value="6.18-rockchip",
    ),
]

class MockDiag(SystemDiagnostics):
    def __init__(self):
        td = Path(tempfile.mkdtemp())
        (td / "sys" / "power").mkdir(parents=True, exist_ok=True)
        (td / "sys" / "power" / "mem_sleep").write_text("s2idle [deep]\\n", encoding="utf-8")
        (td / "etc" / "systemd" / "sleep.conf.d").mkdir(parents=True, exist_ok=True)
        (td / "etc" / "systemd" / "sleep.conf.d" / "10-pinedoctor-sleep.conf").write_text("[Sleep]\\nMemorySleepMode=deep\\n", encoding="utf-8")
        super().__init__(sys_root=td / "sys", etc_root=td / "etc")
    def collect_telemetry(self):
        return mock_snap
    def run_all_diagnostics(self, telemetry=None):
        return mock_snap, list(mock_items)

class TestApp(PineDoctorApp):
    def __init__(self):
        super().__init__(diag=MockDiag())
        self.set_application_id("org.pinephone.PineDoctor.UITest")

    def do_activate(self):
        super().do_activate()
        win = self.get_active_window()
        step = {"n": 0}

        def tick():
            if win._scan_busy:
                return True
            n = step["n"]
            step["n"] += 1
            if n == 0:
                assert win.score_lbl.get_text() == "92"
                min_w, _nat_w, _, _ = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                assert min_w <= 360, f"Minimum width exceeded 360px: {min_w}"
                win.view_stack.set_visible_child_name("diagnostics")
                win._filter_btns["kernel"].set_active(True)
                win._filter_btns["modem"].set_active(True)
                return True
            if n == 1:
                win.view_stack.set_visible_child_name("optimize")
                assert win.sleep_deep_btn.get_active() and not win.sleep_s2idle_btn.get_active()
                min_w2, _, _, _ = win.measure(Gtk.Orientation.HORIZONTAL, -1)
                assert min_w2 <= 360, f"Minimum optimize width exceeded 360px: {min_w2}"
                win.open_root_dialog()
                return True
            if n == 2:
                dlg = win.get_visible_dialog()
                if dlg is not None:
                    dlg.close()
                win._on_export_report()
                reports = list(Path.home().glob("pinedoctor-report-*.md"))
                assert len(reports) == 1, f"Expected exported report in {Path.home()}"
                print("PINEDOCTOR_UI_OK", flush=True)
                self.quit_cleanly()
                return False
            self.quit_cleanly()
            return False

        GLib.timeout_add(180, tick)
        GLib.timeout_add(10000, lambda: (print("UI_TIMEOUT", flush=True), self.quit_cleanly(), False)[2])

sys.exit(TestApp().run([]))
"""
            env = dict(os.environ)
            env["HOME"] = tmp_home
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            env["PINEDOCTOR_ROOT"] = str(Path(__file__).resolve().parents[1])

            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
                tf.write(script)
                sp = tf.name
            try:
                proc = subprocess.run(
                    ["phoc", "-E", f"{sys.executable} -X faulthandler {sp}"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                )
            finally:
                try:
                    os.unlink(sp)
                except OSError:
                    pass

            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertEqual(proc.returncode, 0, f"PineDoctor UI test failed:\n{combined}")
            self.assertIn("PINEDOCTOR_UI_OK", combined)
            self.assertNotIn("Broken accounting of active state", combined)
            self.assertNotIn("Failed to set text", combined)
            self.assertNotIn("UI_TIMEOUT", combined)

    def test_wifi_bt_firmware_flags_raspberry_pi_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fw = Path(tmp) / "fw"
            (fw / "brcm").mkdir(parents=True)
            diag = SystemDiagnostics(sys_root=Path(tmp) / "sys", firmware_root=fw)
            self.assertEqual(diag._check_wifi_bt_firmware().status, "ok")
            (fw / "brcm" / "BCM4345C0.hcd").write_bytes(b"\x00BCM43455 37.4MHz Raspberry Pi 3+-0190\x00")
            item = diag._check_wifi_bt_firmware()
            self.assertEqual(item.status, "error")
            self.assertTrue(item.fix_available and item.requires_root)
            self.assertIn("dpkg-divert", item.fix_command)


if __name__ == "__main__":
    unittest.main()

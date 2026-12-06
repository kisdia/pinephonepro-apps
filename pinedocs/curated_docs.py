"""Curated offline PinePhone Pro documentation covering Mobian, kernel builds, drivers, firmware, and bootloaders."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from .models import DocEntry

DEFAULT_REPO_ROOT = Path("/home/mobian/pinephonepro-apps")


def _doc(
    slug: str,
    category: str,
    breadcrumb: str,
    title: str,
    summary: str,
    content_md: str,
    sort_order: int,
    updated_at: str,
    source_name: str = "PineDocs Field Guide",
    source_url: str = "",
) -> DocEntry:
    return DocEntry(
        slug=slug,
        category=category,
        source_name=source_name,
        source_url=source_url,
        breadcrumb=breadcrumb,
        title=title,
        summary=summary,
        content_md=content_md.strip(),
        sort_order=sort_order,
        updated_at=updated_at,
    )


def _ingest_local_repo_docs(repo_root: Path, updated_at: str) -> List[DocEntry]:
    specs = [
        (
            "repo-kernel-driver-review",
            "kernel",
            "Local Docs › Kernel & Driver Performance Review",
            "Local Kernel & Driver Battery/Speed Review",
            "On-device audit of rk818_battery.patch, dwc3_core.patch, MGLRU, schedutil IRQs, MMC I/O, and EG25-G.",
            repo_root / "docs" / "KERNEL_DRIVER_REVIEW.md",
            3900,
        ),
        (
            "repo-patches-readme",
            "kernel",
            "Local Docs › Kernel Patch Archive Notes",
            "Local Kernel Patches README (rk818 & dwc3)",
            "Notes and verification details for the 6.18-rockchip RK818 fuel-gauge and DWC3 S3 sleep patches.",
            repo_root / "patches" / "README.md",
            3910,
        ),
        (
            "repo-modem-fix",
            "drivers",
            "Local Docs › Quectel EG25-G Modem Hardening",
            "Local EG25-G Modem Fix & Udev Rules Guide",
            "How 81-modem-eg25-ppp.rules prevents stock firmware USB autosuspend disconnects on PinePhone Pro.",
            repo_root / "patches" / "MODEM_FIX.md",
            4900,
        ),
        (
            "repo-setup-tuning",
            "mobian",
            "Local Docs › Mobian Setup & System Tuning",
            "Local Mobian PinePhone Pro Setup & Tuning Guide",
            "Complete Mobian system setup, ZRAM, Phosh tweaks, GPU settings, and installed mobile apps overview.",
            repo_root / "SETUP_AND_TUNING.md",
            2900,
        ),
    ]
    out: List[DocEntry] = []
    for slug, cat, crumb, title, summary, path, order in specs:
        try:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    out.append(
                        _doc(
                            slug=slug,
                            category=cat,
                            breadcrumb=crumb,
                            title=title,
                            summary=summary,
                            content_md=text,
                            sort_order=order,
                            updated_at=updated_at,
                            source_name="On-Device Repo Docs",
                            source_url=f"file://{path}",
                        )
                    )
        except OSError:
            continue
    return out


def get_curated_docs(repo_root: Optional[Path] = None, updated_at: str = "") -> List[DocEntry]:
    """Return all curated Mobian, Kernel, Driver, Firmware, and Bootloader offline guides."""
    stamp = updated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entries: List[DocEntry] = [
        # ------------------------------------------------------------------
        # MOBIAN GUIDES
        # ------------------------------------------------------------------
        _doc(
            slug="mobian-architecture-repos-packages",
            category="mobian",
            breadcrumb="Mobian › OS Architecture, Repos & Core Packages",
            title="Mobian OS Architecture, Repositories & Packages",
            summary="Debian Trixie base, repo.mobian.org, rockchip-support metapackage, non-free-firmware, and safe upgrades.",
            sort_order=2100,
            updated_at=stamp,
            source_url="https://mobian-project.org/",
            content_md="""
# Mobian OS Architecture, Repositories & Core Packages

Mobian runs standard **Debian arm64** (`trixie`) layered with hardware-enablement kernels, U-Boot integration, telephony middleware, and mobile GNOME/Phosh defaults from `https://repo.mobian.org/`.

## APT Repositories & Non-Free Firmware
PinePhone Pro Wi-Fi (`brcmfmac43455-sdio`) requires the `non-free-firmware` component enabled in APT:

```ini
# /etc/apt/sources.list
deb http://deb.debian.org/debian trixie main non-free-firmware
deb http://security.debian.org/ trixie-security main non-free-firmware
```

Mobian's archive sits under `/etc/apt/sources.list.d/` (`URIs: https://repo.mobian.org/`, `Suites: trixie`, `Components: main non-free-firmware`).

## Core PinePhone Pro Metapackages
| Package | Role on PinePhone Pro |
| :--- | :--- |
| `rockchip-support` | Hardware metapackage replacing transitional `pinephonepro-support` |
| `linux-image-6.12-rockchip` / `6.18-rockchip` | Rockchip RK3399S kernels with PinePhone Pro DT & mobile patches |
| `eg25-manager` | Quectel EG25-G power sequencing, AT init, USB sleep/wake & GNSS |
| `firmware-brcm80211` | Broadcom/Cypress BCM43455 Wi-Fi firmware (`brcmfmac43455-sdio.*`) |
| `firmware-misc-nonfree` | Miscellaneous SoC/peripheral non-free firmware blobs |
| `mobian-tweaks-common` / `mobian-tweaks-phosh` | Mobile sysctl, logind power-key rules, Phosh layout & scaling defaults |
| `systemd-zram-generator` | Compressed zram0 swap (~2.8 GiB) critical on 4 GiB RAM |
| `mobile-usb-networking` | USB-C RNDIS/CDC NCM networking gadget on `usb0` (`10.66.0.1`) |
| `u-boot-menu` | Generates `/boot/extlinux/extlinux.conf` entries for installed kernels |

## Useful Maintenance Commands
```bash
sudo apt update && sudo apt full-upgrade
dpkg -l "linux-image*" "rockchip-support" "eg25-manager" "firmware-brcm*"
```

> [!WARNING]
> Do **not** install Debian's `bluez-firmware` package without diverting `/usr/lib/firmware/brcm/BCM4345C0.hcd`: that file targets Raspberry Pi 3+ (`37.4MHz`) and breaks the shared AP6255/BCM43455 SDIO Wi-Fi chip on PinePhone Pro.
""",
        ),
        _doc(
            slug="mobian-phosh-wayland-tuning",
            category="mobian",
            breadcrumb="Mobian › Phosh, Phoc & Wayland Display Tuning",
            title="Phosh, Phoc & Wayland Mobile Tuning",
            summary="Display scaling, Panfrost WebKit workarounds, screenshots, logind power-key behavior, and USB SSH.",
            sort_order=2110,
            updated_at=stamp,
            content_md="""
# Phosh, Phoc & Wayland Mobile Tuning

Mobian uses **Phosh** (GNOME-based mobile shell) atop the **Phoc** (`wlroots`) Wayland compositor driving the 720×1440 (`DSI-1`) panel at `2x` scale (`360×720` logical pixels).

## Power Key & Lockscreen Behavior
`mobian-tweaks-common` configures `/etc/systemd/logind.conf.d/mobile-tweaks.conf` so short power-button presses wake/blank the screen cleanly rather than shutting down:

```ini
[Login]
HandlePowerKey=ignore
HandlePowerKeyLongPress=poweroff
```

## Essential GSettings Keys
```bash
# Check auto-suspend on battery
gsettings get sm.puri.phosh enable-suspend
gsettings set sm.puri.phosh enable-suspend true

# Custom Phosh quick settings tiles
gsettings get sm.puri.phosh.plugins quick-settings

# Phoc / GNOME desktop wallpapers
gsettings get org.gnome.desktop.background picture-uri
```

## GTK4, WebKitGTK 6.0 & Panfrost Stability
- **Mali-T860 / Panfrost**: Set `WEBKIT_DISABLE_DMABUF_RENDERER=1` for WebKitGTK 6.0 apps (PineBrowse, PineCloud, PineWhatsApp) to prevent blank surfaces and EGL/DMABUF crashes under Wayland.
- **Software/RAM savings**: Avoid heavy Electron/Chromium apps on 4 GiB RAM; mask unused desktop helpers (`Smartcard`, `Wacom`, `PrintNotifications`, `Sharing`, `Color`).

## Trimming Slow Boot & Heavy Idle Daemons
```bash
sudo systemctl disable --now NetworkManager-wait-online.service
sudo systemctl mask fwupd.service fwupd-refresh.service
# Keep Docker socket-activated rather than always resident:
sudo systemctl disable --now docker.service containerd.service
sudo systemctl enable --now docker.socket
```
""",
        ),
        _doc(
            slug="mobian-telephony-sms-mms-gps",
            category="mobian",
            breadcrumb="Mobian › Cellular, Voice, SMS, MMS & Hardware GPS",
            title="Cellular, Voice, SMS, MMS & Hardware GPS on Mobian",
            summary="ModemManager, eg25-manager, callaudiod, RT5640 voice routing, mmsd-tng APN/MMSC, and GeoClue2 GPS.",
            sort_order=2120,
            updated_at=stamp,
            content_md="""
# Cellular, Voice, SMS, MMS & Hardware GPS on Mobian

## Stack Overview
1. **`eg25-manager`** initializes the Quectel EG25-G over GPIO + UART + USB (`2c7c:0125`), manages suspend AT commands (`QCFG="risignaltype"`, `sleepind/level`), and polls A-GPS ephemeris.
2. **`ModemManager`** (`mmcli`) manages cellular registration, bearers (`wwu1i4` QMI/RMNET), SMS, and `Modem.Voice` calls.
3. **`callaudiod`** + **ALSA UCM (`PinePhonePro`)** switches RT5640 / PipeWire audio paths between normal playback, earpiece/speakerphone voice calls, and modem I2S PCM.
4. **`mmsd-tng`** handles MMS send/receive in user space (`~/.mms/modemmanager/mms`).

## Quick Diagnostics (`mmcli`)
```bash
nmcli radio wwan
mmcli -L
mmcli -m any
mmcli -m any --location-status
mmcli -m any --location-get
```

## MMS Config (`~/.mms/modemmanager/mms`)
Verify placeholders (`http://mms.invalid` / `apn.invalid`) are replaced with your carrier's real MMSC, MMS APN, and optional proxy, then restart `systemctl --user restart mmsd-tng`.

## Hardware GNSS / GeoClue2 Setup
`eg25-manager` exposes NMEA data to ModemManager. Apps using GeoClue2 (`PineNav`, `PineCamera`, `PinePoint`, `PineContacts`) require matching drop-ins in `/etc/geoclue/conf.d/`:

```ini
# Example: /etc/geoclue/conf.d/pinenav.conf
[pinenav]
allowed=true
system=false
users=
```

After adding drop-ins, run `sudo systemctl restart geoclue.service`. Remember Hardware DIP Switch #1 enables both cellular RF and GNSS; indoor cold fixes can take 30–120s.
""",
        ),
        _doc(
            slug="mobian-power-suspend-zram-storage",
            category="mobian",
            breadcrumb="Mobian › Power, Suspend (deep vs s2idle), ZRAM & Storage",
            title="Power, Suspend (deep vs s2idle), ZRAM & SD Storage",
            summary="Deep S3 vs s2idle trade-offs, brcmfmac suspend hook, power-profiles-daemon, earlyoom, and exFAT SD repair.",
            sort_order=2130,
            updated_at=stamp,
            content_md="""
# Power, Suspend (deep vs s2idle), ZRAM & SD Storage

## Deep Suspend (`[deep]`) vs `s2idle`
| Mode | Standby Draw | Reliability on RK3399S | Notes |
| :--- | :--- | :--- | :--- |
| `deep` (S3) | ~10–25 mA | High *with* `brcmfmac` sleep hook + `dwc3_core.patch` | Best battery life; turns off SoC rails |
| `s2idle` | ~180–350 mA | Highest (no PSCI S3 power-down race) | Recommended if `deep` ever hangs on your carrier/kernel |

Persist via `/etc/systemd/sleep.conf.d/10-pinedoctor-sleep.conf`:
```ini
[Sleep]
MemorySleepMode=deep
```
And install `/usr/lib/systemd/system-sleep/50-pinephone-brcmfmac.sh` (executable `0755`) to unload `brcmfmac_wcc` then `brcmfmac` before suspend and reload them on resume. Note: Debian's `systemd-sleep` reads hooks from `/usr/lib/systemd/system-sleep/`, **not** `/etc/systemd/system-sleep/`.

## Power Profiles & User Service Fixes
- Install `power-profiles-daemon` (`sudo apt install power-profiles-daemon`) to clear `gsd-power` `UPower.PowerProfiles` DBus errors and enable Balanced / Power-Saver switching (`powerprofilesctl get`).
- Clear `gnome-clocks.service` ambient capability errors in unprivileged sessions with `/etc/systemd/user/gnome-clocks.service.d/10-no-ambient-cap.conf`:
```ini
[Service]
AmbientCapabilities=
```

## SD Card (`/media/sd`) Repair & Mounting
`/dev/mmcblk1p1` mounts at `/media/sd` with `exfat,noatime,nofail,x-systemd.device-timeout=5s`. If an unclean shutdown flags a dirty exFAT volume (`Volume was not properly unmounted`):
```bash
sudo apt install exfatprogs
sudo umount /media/sd
sudo fsck.exfat -p /dev/mmcblk1p1
sudo fsck.exfat -n /dev/mmcblk1p1
sudo mount /media/sd
```

## Memory & EarlyOOM Guard (`/etc/default/earlyoom`)
Keep ~2.8 GiB ZRAM (`lz4`, `vm.swappiness=100`, `vm.page-cluster=0`) alongside `earlyoom` avoiding `phosh`, `phoc`, `pipewire`, `ModemManager`, `eg25-manager`, and `sshd`.
""",
        ),
        # ------------------------------------------------------------------
        # KERNEL BUILD GUIDES
        # ------------------------------------------------------------------
        _doc(
            slug="kernel-build-mobian-rockchip",
            category="kernel",
            breadcrumb="Kernel Build › Mobian linux-rockchip (.deb) Workflow",
            title="Building Mobian linux-rockchip Kernel Packages",
            summary="Clone Salsa rockchip-linux, apply local patches, cross-compile or build .deb packages, and test safely.",
            sort_order=3100,
            updated_at=stamp,
            content_md="""
# Building Mobian `linux-rockchip` Kernel Packages

Mobian packages PinePhone Pro kernels as standard Debian `.deb` archives (`linux-image-<ver>-rockchip`) from Salsa (`Mobian-team/devices/kernels/rockchip-linux`).

## 1. Prerequisites (Cross-Build Host or On-Device)
```bash
sudo apt install build-essential bc bison flex libssl-dev libelf-dev \
  libncurses-dev dwarves git debhelper-compat rsync kmod cpio
# On an x86_64 host, also add:
sudo apt install crossbuild-essential-arm64
```

## 2. Clone & Configure Source
```bash
git clone --depth=1 https://salsa.debian.org/Mobian-team/devices/kernels/rockchip-linux.git
cd rockchip-linux
# Optional: check current running config on the phone
zcat /proc/config.gz > .config 2>/dev/null || cp /boot/config-$(uname -r) .config
```

## 3. Useful Config Options to Enable (`scripts/config`)
- `CONFIG_TCP_CONG_BBR=y` / `CONFIG_DEFAULT_BBR=y` (improved throughput on cellular LTE loss)
- `CONFIG_IOSCHED_KYBER=m` (low-latency flash I/O alternative alongside `none`)
- `CONFIG_PSI=y` and `CONFIG_LRU_GEN=y` / `CONFIG_LRU_GEN_ENABLED=y` (MGLRU)
- `CONFIG_PSTORE_RAM=y` (ramoops crash/oops persistence across warm reboots)

## 4. Build Debian Kernel Packages
Cross-compile from fast x86_64 host:
```bash
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- olddefconfig
make -j$(nproc) ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- bindeb-pkg
```
Or build directly inside a Debian packaging tree (`dpkg-buildpackage -aarm64 -b -uc -us`). Copy the generated `linux-image-*.deb` (and `linux-headers-*.deb` if needed) to the phone and install with:
```bash
sudo dpkg -i linux-image-*.deb
sudo u-boot-update
```
Always keep the previous working kernel (`linux-image-6.12-rockchip` or `6.18-rockchip`) installed so you can pick it at boot via U-Boot if a new build fails.
""",
        ),
        _doc(
            slug="kernel-build-mainline-megi",
            category="kernel",
            breadcrumb="Kernel Build › Mainline & megi (megous/linux) Kernel",
            title="Building Mainline / Megi (megous) Kernel & Device Tree",
            summary="Out-of-tree mainline compilation with rk3399-pinephone-pro.dtb, extlinux.conf, and multi-kernel U-Boot fallback.",
            sort_order=3110,
            updated_at=stamp,
            content_md="""
# Building Mainline / Megi (`megous`) Kernel & Device Tree

Ondřej Jirman (**megi**) maintains mainline-adjacent PinePhone / PinePhone Pro branches (`orange-pi-6.x`) containing early camera, Type-C DisplayPort, battery, and sleep fixes before they land upstream.

## Building `Image`, Modules & `rk3399-pinephone-pro.dtb`
```bash
export ARCH=arm64
export CROSS_COMPILE=aarch64-linux-gnu-
make defconfig   # or pinephone_pro_defconfig in megi's tree
make menuconfig
make -j$(nproc) Image dtbs modules
```

## Staging into `/boot` + `/lib/modules`
1. Install modules to a staging directory (or directly onto rootfs if native):
   ```bash
   sudo make ARCH=arm64 INSTALL_MOD_PATH=/ modules_install
   sudo cp arch/arm64/boot/Image /boot/vmlinuz-custom
   sudo cp arch/arm64/boot/dts/rockchip/rk3399-pinephone-pro.dtb /boot/dtbs/custom-rk3399-pinephone-pro.dtb
   sudo update-initramfs -c -k <kernelrelease>
   ```
2. Update U-Boot menu safely (`/etc/u-boot-menu/conf.d/99-pinephonepro.conf` + `sudo u-boot-update`), keeping `U_BOOT_DEFAULT="l0"` on your known-good kernel.

## Kernel Cmdline Essentials on PinePhone Pro
Check `/proc/cmdline`:
```text
root=UUID=... consoleblank=0 loglevel=3 ro quiet splash plymouth.ignore-serial-consoles vt.global_cursor_default=0 reboot=panic_warm
```
`reboot=panic_warm` preserves RAM contents (`ramoops`/`pstore`) across warm panic resets when debugging crashes.
""",
        ),
        _doc(
            slug="kernel-patches-sysctl-debugging",
            category="kernel",
            breadcrumb="Kernel Build › Custom Patches, Sysctl & Crash Debugging",
            title="Kernel Patches, Sysctl/Tmpfiles & Debugging (pstore / UART)",
            summary="rk818_battery & dwc3_core patches, MGLRU/THP/schedutil runtime tuning, pstore, and 3.5mm UART serial logs.",
            sort_order=3120,
            updated_at=stamp,
            content_md="""
# Kernel Patches, Sysctl/Tmpfiles & Debugging

## Custom 6.18-rockchip Patches (in `/home/mobian/pinephonepro-apps/patches/`)
1. **`rk818_battery.patch`**: Uses raw `rsoc` instead of artificially lowered `dsoc` (~30% stranded capacity on stock driver), preventing false 0% shutoffs when the battery still sits around ~3.6–3.8 V. Note: `STATUS_FULL` can report early during CV charging taper.
2. **`dwc3_core.patch`**: Permits USB3 DWC3 controller suspend during S3 `deep` sleep (note review recommendation: gate on `!dwc->connected` / pull-up state when USB host/gadget is active).

## Runtime Kernel & VM Tuning Summary
| Target | Path | Recommended Value | Benefit |
| :--- | :--- | :--- | :--- |
| CPU DVFS | `/sys/devices/system/cpu/cpufreq/policy{0,4}/schedutil/rate_limit_us` | `10000` (A53), `5000` (A72) | Cuts I2C RK818 regulator IRQ storms |
| GPU Devfreq | `/sys/class/devfreq/ff9a0000.gpu/polling_interval` | `100` (ms) | Reduces Panfrost DVFS overhead |
| Thermal Governor | `/sys/class/thermal/thermal_zone{0,1,2}/policy` | `power_allocator` | Smooth IPA throttling under load |
| THP | `/sys/kernel/mm/transparent_hugepage/enabled` | `madvise` (`defrag=defer+madvise`) | Avoids 2 MiB bloat on 4 GiB RAM |
| MGLRU | `/sys/kernel/mm/lru_gen/enabled` | `y` (`0x0001` on ARMv8.0 RK3399) | Faster page reclaim without A-bit HW |
| MGLRU TTL | `/sys/kernel/mm/lru_gen/min_ttl_ms` | `1000` | Shields active UI working set |
| VM Sysctls | `/etc/sysctl.d/99-pinephonepro-*.conf` | `swappiness=100`, `watermark_boost_factor=0`, `dirty_writeback_centisecs=1500` | Low-stall ZRAM + batched eMMC writes |
| MMC Queue | `/sys/block/mmcblk*/queue/scheduler` & `read_ahead_kb` | `none`, `256` | Lower flash latency |
| IMU Sensor | `/sys/bus/iio/devices/iio:device*/sampling_frequency` | `20` (Hz on `mpu6500`) | Cuts continuous IIO wakeups ~60% |

## Debugging Deep-Sleep Hangs & Kernel Panics
- **Previous boot logs**: `sudo journalctl -b -1 -n 120` and `sudo journalctl -b -1 -p 0..3` show whether the phone died on `PM: suspend entry (deep)` or a kernel Oops.
- **`/sys/fs/pstore`**: Inspect after warm panic reboots for `dmesg-ramoops-*`.
- **Console suspend**: Append `no_console_suspend` temporarily when diagnosing suspend lockups via 3.5 mm jack UART (DIP switch #6 **OFF**, 1500000 baud `8N1`).
""",
        ),
        # ------------------------------------------------------------------
        # DRIVERS & HARDWARE GUIDES
        # ------------------------------------------------------------------
        _doc(
            slug="drivers-rk3399s-panfrost-vpu",
            category="drivers",
            breadcrumb="Drivers › RK3399S SoC, Panfrost GPU & Video Decode",
            title="RK3399S SoC, Panfrost GPU & Hardware Video Decode",
            summary="big.LITTLE OPP frequency caps, Mali-T860 Panfrost GLES, V4L2 rkvdec/hantro H.264/VP9, and thermals.",
            sort_order=4100,
            updated_at=stamp,
            content_md="""
# RK3399S SoC, Panfrost GPU & Hardware Video Decode

The PinePhone Pro uses Rockchip's **RK3399S** SoC — a mobile-binned variant of the RK3399:
- **CPU**: Quad Cortex-A53 (`policy0`, capped at 1.0–1.4 GHz; `cpufreq_dt`) + Dual Cortex-A72 (`policy4`, binned at 1.5 GHz OPP cap for mobile thermal/PMIC envelope).
- **GPU**: Arm **Mali-T860 MP4** (`ff9a0000.gpu`) driven by the open-source **`panfrost`** DRM/Mesa driver (OpenGL ES 3.1).
- **Video Decode VPU**: Stateless V4L2 **`rkvdec`** (`v4l2slh264dec`, `v4l2slvp9dec` for H.264/VP9 hardware decode up to 4K) + **`hantro_vpu`** (MPEG2/VP8/H.264 + JPEG). Notice RK3399 has **no AV1 hardware decoder**, so excluding AV1 streams in players (like PineTube) prevents software CPU saturation.

## Inspecting Live Clocks & Thermal Zones
```bash
cat /sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq
cat /sys/devices/system/cpu/cpufreq/policy4/scaling_cur_freq
grep . /sys/class/thermal/thermal_zone*/type /sys/class/thermal/thermal_zone*/temp
cat /sys/class/devfreq/ff9a0000.gpu/cur_freq
```
Recommended thermal policy is `power_allocator` across `rk818-battery`, `cpu-thermal`, and `gpu-thermal`.
""",
        ),
        _doc(
            slug="drivers-pmic-rk818-usb-pd",
            category="drivers",
            breadcrumb="Drivers › RK818 PMIC, Fuel Gauge & USB-C PD (FUSB302/DWC3)",
            title="Power Management: RK818 PMIC, Battery & USB-C PD (FUSB302/DWC3)",
            summary="rk818-battery, rk818-charger input current limits, FUSB302 TCPM, DWC3 dual-role USB, and DP Alt Mode.",
            sort_order=4110,
            updated_at=stamp,
            content_md="""
# Power Management: RK818 PMIC, Battery & USB-C PD

## Key Kernel Drivers
| Driver | Bus / DT Node | Responsibility |
| :--- | :--- | :--- |
| `rk808` / `rk808-regulator` / `rk808-rtc` | `i2c@ff3c0000/pmic@1c` (`rk818`) | Core buck/LDO voltage rails, RTC (`rtc0`), power button |
| `rk818-charger` | `rk818-charger.3.auto` | USB/PD input current limit (500–3000 mA) & CC/CV Li-Ion charging |
| `rk818-battery` | `rk818-battery.2.auto` | Coulomb counter (`rsoc`/`dsoc`), OCV calibration, thermistor, 3.4V min cutoff |
| `fusb302` / `tcpm` | `i2c@ff3d0000/typec-portc@22` | USB-C Power Delivery negotiation, CC orientation, role swap |
| `typec-extcon` | Platform bridge | Broadcasts SDP/CDP/DCP/USB-Host/DisplayPort Alt-Mode state |
| `dwc3` / `dwc3-of-simple` | `fe800000.usb` | USB 3.0 OTG host (`xhci`) & USB peripheral gadget (`g1`) |
| `cdn-dp` / `phy-rockchip-typec` | `phy@ff7c0000` | 4K DisplayPort Alt Mode out over USB-C docks |

## Brownout & Low-Battery Warning
Keep battery voltage >= `3650 mV` under load on battery before firing heavy bursts (13MP rear camera + LED flash + LTE TX). Below ~`3450–3550 mV`, peak current spikes trigger `rk818-bat: lower power yet, power off system!` instant PMIC shutoff.

```bash
cat /sys/class/power_supply/rk818-battery/uevent
cat /sys/class/power_supply/rk818-usb/uevent
```
""",
        ),
        _doc(
            slug="drivers-wireless-brcmfmac-eg25",
            category="drivers",
            breadcrumb="Drivers › Wireless & Cellular (AP6255 brcmfmac & Quectel EG25-G)",
            title="Wireless & Cellular Drivers: AP6255 (brcmfmac) & Quectel EG25-G",
            summary="brcmfmac SDIO Wi-Fi + brcmfmac_wcc, hci_uart Bluetooth, qmi_wwan/option modem drivers, and udev persist rules.",
            sort_order=4120,
            updated_at=stamp,
            content_md="""
# Wireless & Cellular Drivers: AP6255 (`brcmfmac`) & Quectel EG25-G

## Wi-Fi & Bluetooth (`AzureWave AW-CM256SM` / BCM43455)
- **Wi-Fi (`brcmfmac` + `brcmfmac_wcc`)**: Attached over SDIO (`fe310000.mmc` / `mmc0`). Requires `brcmutil` and `cfg80211`. Note that unloading Wi-Fi before suspend requires removing **`brcmfmac_wcc` first**, then **`brcmfmac`**.
- **Bluetooth (`hci_uart` / `btbcm` + `bnep`/`rfcomm`)**: Attached over UART (`serial0-0`) with Broadcom H4 protocol.
- **Power Save**: Ensure `sudo iw dev wlan0 get power_save` reports `on` to avoid high idle Wi-Fi draw.

## Cellular Modem (`Quectel EG25-G`, USB `2c7c:0125`)
- **Drivers**: `qmi_wwan` + `cdc_wdm` (`cdc-wdm0` QMI control + `wwu1i4` network interface) and `option` USB serial (`ttyUSB0` DM, `ttyUSB1` NMEA GPS, `ttyUSB2` AT, `ttyUSB3` PPP/modem).
- **Suspend / Disconnect Trap**: Stock Quectel firmware defaults USB `power/control=auto`, `autosuspend_delay_ms=3000`, `persist=0`, causing random `Modem/0 -> Modem/1` USB drops. Fix via `/etc/udev/rules.d/81-modem-eg25-ppp.rules`:

```udev
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/autosuspend_delay_ms", ATTR{power/autosuspend_delay_ms}="-1"
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/persist", ATTR{power/persist}="1"
```
""",
        ),
        _doc(
            slug="drivers-cameras-audio-sensors-pogo",
            category="drivers",
            breadcrumb="Drivers › Cameras, Display, Audio, Sensors & Pogo Accessories",
            title="Cameras, Display, Audio, Sensors & Pogo Pin Accessories",
            summary="IMX258 + OV8858 + DW9714 + rkisp1/PipeWire/libcamera, RT5640, MPU6500 IMU, and pogo kb151.",
            sort_order=4130,
            updated_at=stamp,
            content_md="""
# Cameras, Display, Audio, Sensors & Pogo Accessories

| Subsystem | Hardware IC | Kernel Driver / Interface | Notes |
| :--- | :--- | :--- | :--- |
| Rear Camera | Sony `IMX258` (13MP) | `imx258` + `dw9714` VCM + `rkisp1` | PipeWire / `libcamera` `Video/Source`, 4208×3120 |
| Front Camera | OmniVision `OV8858` (5MP) | `ov8858` + `rkisp1` | `sensor_rotation=90` |
| Camera Flash | `AW3641EDNR` | GPIO / V4L2 flash LED | High battery current draw on torch/flash |
| Display Panel | Hannstar / `HX8394` | `panel_himax_hx8394` (`DSI-1`) | 720×1440 @ 60 Hz |
| Touchscreen | Goodix `GT917S` / `GT1158` | `goodix_ts` (`3-0014`) | Multi-touch |
| Audio Codec | Realtek `RT5640` | `snd_soc_rt5640` + `simple_card` | Speaker, earpiece, headset, EG25 I2S call routing |
| IMU (6-axis) | TDK `MPU-6500` | `inv_mpu6050` (`iio:device*`) | Lower `sampling_frequency` from 50 Hz -> **20 Hz** |
| Magnetometer | Voltafield `AF8133J` | `af8133j` (IIO) | Compass heading |
| Light / Prox | Sensortek `STK3311-A` | `stk3310` (IIO) | Screen proximity off during calls + auto-brightness |
| Pogo Keyboard | `pinephone-keyboard` | `pinephone_keyboard` (`i2c-5 0x15`) | Returns `-6` in dmesg when case is detached (harmless) |
""",
        ),
        # ------------------------------------------------------------------
        # FIRMWARE MATRIX
        # ------------------------------------------------------------------
        _doc(
            slug="firmware-complete-matrix",
            category="firmware",
            breadcrumb="Firmware › Complete Firmware Matrix & Compatibility Guide",
            title="PinePhone Pro Complete Firmware Matrix & Compatibility Guide",
            summary="Required Wi-Fi/Modem/Boot firmware, critical RPi bluez-firmware warning, EG25 updates, and dmesg checks.",
            sort_order=5100,
            updated_at=stamp,
            content_md="""
# PinePhone Pro Complete Firmware Matrix & Compatibility

## 1. Wi-Fi (`brcmfmac` — AP6255 / BCM43455)
Provided by Debian's `firmware-brcm80211` in `/usr/lib/firmware/brcm/`:
- **`brcmfmac43455-sdio.bin`** -> symlink to `../cypress/cyfmac43455-sdio.bin` (required)
- **`brcmfmac43455-sdio.clm_blob`** -> regulatory Country Locale Matrix (required)
- **`brcmfmac43455-sdio.pine64,pinephone-pro.txt`** -> board NVRAM calibration file (required)

## 2. Bluetooth (`hci0` — BCM4345C0 / AP6255)
> [!CAUTION]
> **NEVER allow Debian `bluez-firmware`'s `/usr/lib/firmware/brcm/BCM4345C0.hcd` to load unpatched on PinePhone Pro!**
> Debian's `bluez-firmware` ships a **Raspberry Pi 3+** patch (`BCM43455 37.4MHz Raspberry Pi 3+-0190`). Because Wi-Fi and Bluetooth share the same `BCM43455` silicon, loading that Pi patch makes `brcmfmac` fail with `brcmf_sdio_bus_rxctl: resumed on timeout` (`-110` / `failed to bring up cfg80211`)!

Keep Bluetooth on ROM firmware (or only use an authentic Pine64/AP6255 board-verified `.pine64,pinephone-pro.hcd` if available). If `bluez-firmware` was ever installed, divert the file permanently (survives upgrades):
```bash
sudo dpkg-divert --local --rename \
  --divert /usr/lib/firmware/brcm/BCM4345C0.hcd.rpi-disabled \
  --add /usr/lib/firmware/brcm/BCM4345C0.hcd
```

## 3. Quectel EG25-G Modem Firmware
- **Stock Quectel FW** (`EG25GGBR07A08M2G`): Factory firmware; stable cellular + VoLTE once `81-modem-eg25-ppp.rules` sets USB `control=on, persist=1`.
- **Community / Biktorgj Open Firmware** (`pinephone-eg25-firmware`): Open-source userspace + modem ADSP/VoLTE enhancements (`community_fw` USB serial). Flashed via `qfirehose` or `fwupd` (careful: verify exact partition/MBN compatibility).

## 4. SPI NOR / Early Boot Firmware
- **Tow-Boot** (`spi.installer.img`): Resides on the 16 MiB SPI NOR flash (`mtd0`); bundles Rockchip TF-A (`bl31`) + DDR init + U-Boot so eMMC and SD OS images need not carry fragile early SoC blobs.
- **Rockchip `rkbin` (`TPL`/`SPL` + `TF-A`)**: Used when building standalone U-Boot images without Tow-Boot.

## 5. Harmless vs Actionable Firmware Messages in `dmesg`
- **Harmless**: `Direct firmware load for brcm/brcmfmac43455-sdio.pine64,pinephone-pro.bin failed with error -2` (falls back immediately to `brcmfmac43455-sdio.bin`).
- **Harmless**: `Goodix-TS 3-0014: Direct firmware load for goodix_1158_cfg.bin failed with error -2` (uses built-in OTP config).
- **Harmless**: `BCM: firmware Patch file not found ... BCM4345C0.hcd` (expected while RPi blob is safely diverted).
- **Actionable**: `brcmfmac: brcmf_sdio_bus_rxctl: resumed on timeout` -> check for foreign `BCM4345C0.hcd` or reload `brcmfmac_wcc`/`brcmfmac`.
""",
        ),
        # ------------------------------------------------------------------
        # BOOTLOADERS & HARDWARE SWITCHES
        # ------------------------------------------------------------------
        _doc(
            slug="bootloaders-switches-maskrom",
            category="bootloaders",
            breadcrumb="Bootloaders › Boot Order, DIP Switches (1-6) & Maskrom Recovery",
            title="Boot Order, Privacy Switches (DIP 1-6), Tow-Boot LEDs & Maskrom",
            summary="SPI -> eMMC -> microSD boot priority, Tow-Boot button combos, Maskrom RE button, and UART switch #6.",
            sort_order=6100,
            updated_at=stamp,
            source_url="https://pine64.org/documentation/PinePhone_Pro/_full/",
            content_md="""
# Boot Order, Privacy Switches (DIP 1-6), Tow-Boot LEDs & Maskrom

## Boot Priority (RK3399S BootROM)
1. **SPI NOR flash (`mtd0`)** — checked first. If **Tow-Boot** is flashed here, it normalizes boot across eMMC and microSD.
2. **Internal eMMC (`mmcblk2`)** — checked second.
3. **microSD card (`mmcblk1`)** — checked third (or prioritized dynamically when holding Volume Down in Tow-Boot).

## Tow-Boot LED & Button Combos (Early Boot)
| Action | LED Color | Result |
| :--- | :--- | :--- |
| Normal power on | Red -> Yellow/Green -> Blue (OS) | Boots default eMMC OS |
| Hold **Volume Down** during early Yellow LED | Blue/Aqua flash | Forces boot from **microSD card** |
| Hold **Volume Up** during early Red/Yellow LED | Blue/Green solid | Exposes internal eMMC over USB-C as a USB drive! |

## Privacy DIP Switches (Under Back Cover, Near SIM/SD Slot)
| Switch # | Subsystem | **ON (Up)** | **OFF (Down)** |
| :--- | :--- | :--- | :--- |
| **1** | Modem & GNSS | Cellular 2G/3G/4G + GPS enabled | Modem hardware powered off |
| **2** | Wi-Fi & BT | AW-CM256SM powered on | Wi-Fi & Bluetooth powered off |
| **3** | Microphones | On-board mics active | On-board mics disconnected (3.5mm still works) |
| **4** | Rear Camera | IMX258 camera powered on | Rear camera disconnected |
| **5** | Front Camera | OV8858 camera powered on | Front camera disconnected |
| **6** | Headphone / UART | Normal 3.5 mm stereo + mic | **Switches 3.5 mm jack to Hardware UART serial console (1500000 8N1)** |

## Hardware Maskrom Recovery (`RE` Button)
If both SPI and eMMC bootloaders become unbootable:
1. Remove back cover & battery/SD card, hold the tiny **`RE`** button next to the reset/switches on the midframe.
2. Connect USB-C to a Linux host while holding `RE` for ~2 seconds (`lsusb` shows `2207:330c Fuzhou Rockchip Electronics RK3399 Maskrom`).
3. Erase/reflash SPI or load `rk3399_loader` + `tow-boot` via `rkdeveloptool`.
""",
        ),
    ]
    root = repo_root if repo_root is not None else DEFAULT_REPO_ROOT
    entries.extend(_ingest_local_repo_docs(root, stamp))
    return entries

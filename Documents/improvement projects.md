# PinePhone Pro improvement projects

Last updated: 2026-12-06 · Device: PinePhone Pro, Mobian (Debian 13), kernel `6.18-rockchip` 6.18.7-1

This document lists the system-level projects that would make the phone faster,
more stable and longer-running, and records what has been done on each. It
complements `Performance & Battery Efficiency Review .md`, which covers the apps.

**Contents**

1. [Overview](#1-overview)
2. [Project 10: camera pipeline](#2-project-10-camera-pipeline)
3. [Project 11: graphics and WebKit](#3-project-11-graphics-and-webkit)
4. [Progress log](#4-progress-log)
5. [RK818 driver rewrite: review notes](#5-rk818-driver-rewrite-review-notes)
6. [Actions that need root](#6-actions-that-need-root)

**Status in one paragraph.** Projects 1, 5 and 2 have been started. The power
measurement tool works and has recorded two runs. The kernel build pipeline is
written and checked up to the compile step. The new RK818 driver is written,
passes its unit tests and compiles cleanly against the Mobian 6.18.66 tree.
**No kernel has been built in full, installed or booted, so nothing in the new
driver has run on hardware yet.** Nothing has been committed to git.

---

## 1. Overview

### 1.1 The device

| Part | Detail |
|---|---|
| SoC | Rockchip RK3399S: 4× Cortex-A53 (max 1008 MHz), 2× Cortex-A72 (max 1500 MHz) |
| Memory | 4 GB LPDDR4, zram swap |
| GPU | Mali-T860, Panfrost driver, Mesa 25.0.7, OpenGL ES only (no Vulkan) |
| Power | RK818 PMIC (charger and fuel gauge, 10 mΩ sense resistor), FUSB302 USB-C |
| Radios | Quectel EG25-G modem, BCM43455 Wi-Fi/Bluetooth |
| Cameras | IMX258 (rear), OV8858 (front), Rockchip ISP1, libcamera 0.4.0 |
| Display stack | Phosh, phoc 0.46.0, wlroots 0.18.2, GTK 4.18.6, WebKitGTK 2.54.3 |

### 1.2 Main findings

Each finding was observed on this phone on 2026-12-06 without root access.

| # | Finding | Evidence | Project |
|---|---|---|---|
| A | **Thermal governor has no power budget, so the CPU and GPU are held near minimum speed once warm.** The `power_allocator` governor is selected by `/etc/tmpfiles.d/pinephonepro-thermal-vm.conf`, but the device tree gives it no `sustainable-power`, so it assumes about 350 mW per zone. The CPU alone can draw about 1.9 W. | Throttled in 56 % of samples of a 90 s session at 67 °C; GPU capped to 297–600 MHz at only 58 °C. | 4 |
| B | **The battery driver reports wrong values.** It showed "Full, 100 %" for 20 minutes while its own current reading summed to 202 mAh of discharge. | Section 5.2 | 2 |
| C | **The kernel is 59 stable releases behind Mobian** (6.18.7 against 6.18.66) and its configuration is a generic server-style one: `NO_HZ_FULL`, 512 CPUs, huge pages always on, no TEO idle governor, xz modules. | `/boot/config-6.18-rockchip` | 5 |
| D | **The PMIC I2C bus raises 750–870 interrupts per second** all the time, and the low-battery interrupt fired 4,397 times in one boot. The vendor battery driver reads registers one byte at a time and its low-voltage handler only prints. | `/proc/interrupts` | 2 |
| E | **Suspend relies on a workaround** that ignores a USB controller error instead of fixing it. | `patches/dwc3_core.patch` | 3 |
| F | **Camera tuning files are minimal**: no colour matrix, gamma or noise reduction, so PineCamera corrects colour on the CPU. | Section 2 | 10 |
| G | **Three apps turn off WebKit's GPU buffer sharing** to avoid crashes, so web content takes a slower path. | Section 3 | 11 |
| H | Boot waits about 31 s on NetworkManager; cause unknown without the system journal. | `systemd-analyze` | 6 |
| I | The repository's `docs/KERNEL_DRIVER_REVIEW.md` lists `power_allocator` as "keep as-is" and quotes tuning values that are not live. Finding A contradicts it; that document needs correcting. | | 4 |

### 1.3 Project list

| # | Project | Goal | Kind | Status |
|---|---|---|---|---|
| 1 | Power measurement harness | Repeatable numbers for every other project | Tool | **Working**, baseline on battery still to record |
| 2 | RK818 charger and fuel-gauge driver | Correct battery level and status, fewer wake-ups | Driver rewrite | **Written and unit-tested**, not yet run on hardware |
| 3 | USB controller (DWC3 / Type-C) suspend | Reliable suspend without the workaround | Driver fix | Workaround carried in the patch queue |
| 4 | Thermal budgets and energy model | Remove finding A | Device tree | **Patch written**, values not calibrated |
| 5 | Own kernel pipeline | Build, patch and update the kernel reproducibly | Tooling | **Written**, full build not yet run |
| 6 | Modem firmware and autosuspend, boot stall | Lower idle drain, faster boot | Firmware / config | Not started |
| 7 | Memory (DDR) frequency scaling | Lower idle and light-load power | Driver / firmware | Not started |
| 8 | Bootloader refresh | Faster boot, current DDR and power init | Firmware | Not started |
| 9 | Bluetooth and Wi-Fi firmware | Stable coexistence | Firmware | Not started (known conflict noted) |
| 10 | Camera pipeline | Correct colour without CPU work, full-resolution capture | Tuning / driver | Not started, plan in section 2 |
| 11 | Graphics: Panfrost, phoc, WebKit | GPU path for web content, no crashes | Driver / stack | Not started, plan in section 3 |
| 12 | App launcher (pre-warmed Python/GTK) | Faster app start | Userspace | Not started |
| 13 | Voltage and frequency switching audit | Fewer, cheaper CPU frequency changes | Driver / DT | Not started |

Order of work agreed so far: **1 → 5 → 2**. Project 4 is the cheapest large win
for UI speed and has a no-rebuild fix ready (section 6).

---

## 2. Project 10: camera pipeline

### 2.1 Why

PineCamera works, but a large share of its code exists to hide faults in the
layers below it. Each workaround costs CPU time, heat and battery during the one
activity where the phone is already at its limit.

### 2.2 Current state

| Area | What is there today | Consequence |
|---|---|---|
| Tuning, rear (`/usr/share/libcamera/ipa/rkisp1/imx258.yaml`) | Agc, Awb, BlackLevelCorrection, LensShadingCorrection | No colour matrix, gamma or denoise from the ISP |
| Tuning, front (`ov8858.yaml`) | Agc, Awb, LensShadingCorrection | Also no black-level correction: lifted, tinted shadows |
| Lens shading tables | Only for full sensor size (4208×3120, 3264×2448) | Not applied in the binned modes used for preview and video |
| White balance | `cam -l` logs "Failed to parse 'colourGains' parameter … manual colour temperature will not work properly" | No manual white balance |
| Colour | Done in the app with OpenCV matrices (`pinecamera/color_calib.py`) | A full-frame CPU pass per image |
| Rear full resolution | Blocked in the app (`_native_4208_blocked = True`, `pinecamera/pipeline.py:150`) | 13 MP sensor cannot be used at 13 MP |
| Frame corruption | App repairs "green dash" rows with zeroed chroma (`pipeline.py` near line 798) | Points to data errors on the sensor link |
| Exposure start-up | App waits for exposure to settle and drives the front camera exposure itself | Slow first frame |
| Focus motor (`dw9714`) | Appeared powered while both sensors were suspended | Possible constant drain; to confirm |

The installed libcamera already supports more than the tuning files use: its
RkISP1 module contains Ccm, ColorProcessing, Dpf (denoise), Filter (sharpen),
GammaOutCorrection, GammaSensorLinearization and Lux. So most of the gain needs
**no code**, only measured tuning data.

### 2.3 Work packages

**10a. Calibrated tuning files (no kernel work, no root).**

1. Capture raw frames from each sensor: a colour chart and a flat, evenly lit
   white surface, under at least two light sources (daylight, warm indoor).
2. Run libcamera's tuning tool (`utils/tuning`, RkISP1 support) to produce lens
   shading tables for every sensor mode in use, colour matrices per colour
   temperature, and white-balance gain curves.
3. Add the missing blocks: Ccm, GammaOutCorrection, Dpf, Filter, and
   BlackLevelCorrection for the OV8858.
4. Test without touching system files: libcamera reads the file named in the
   environment variable `LIBCAMERA_RKISP1_TUNING_FILE`. Ship the files in the
   repository and let PineCamera set the variable.
5. Remove the OpenCV colour pass from PineCamera once output matches or beats it.

**10b. Full-resolution rear capture (kernel).** Find why 4208×3120 fails: sensor
link frequency and lane settings in the device tree, the ISP's input limits, or
receiver timing. Needs the kernel log while reproducing (root).

**10c. Frame corruption (kernel).** The green-dash rows suggest receive errors on
the camera link. Read the ISP error counters while streaming (root), then adjust
link timing or lane settings. The goal is to delete the repair code in the app.

**10d. Power (kernel and device tree).** Confirm whether the focus motor and
sensor supplies stay on when the camera is closed; fix the runtime power
handling if so. Measure with the project 1 tool, camera closed against never
opened since boot.

**10e. Offer the tuning files upstream** to libcamera so they survive upgrades.

### 2.4 Acceptance criteria

| Measure | Today | Target |
|---|---|---|
| CPU colour correction per still | Full-frame OpenCV pass | None |
| Rear still resolution | Limited below 13 MP | 4208×3120 |
| Corrupted rows repaired per 1,000 frames | Not counted (add a counter first) | 0 |
| Preview power, measured with `ppp_power.py` | Not yet recorded | Recorded before and after; lower |
| Idle power after closing the camera | Not yet recorded | Same as before first use |

### 2.5 Risks and effort

- 10a needs a colour chart and controlled light; the result is only as good as
  the captures. About a week including the app clean-up.
- 10b and 10c are investigations with unknown depth; they depend on project 5
  (ability to build and boot a patched kernel).
- libcamera in Debian 13 is 0.4.0. A newer libcamera has better RkISP1 support,
  but changing it also changes app behaviour; treat as a separate step.

---

## 3. Project 11: graphics and WebKit

### 3.1 Why

Scrolling and animation smoothness is the most visible performance property of
the phone. Two things currently hold it back: the GPU is throttled for no good
reason (finding A, project 4), and web-based apps avoid the GPU buffer-sharing
path because it crashes.

### 3.2 Current state

| Item | Detail |
|---|---|
| Workaround | `WEBKIT_DISABLE_DMABUF_RENDERER=1` set in `pinetrip/main.py:30`, `pinecloud/main.py:12`, `pinewhatsapp/main.py:12` |
| Stated reason | "Avoid RK3399 Panfrost + wlroots/phoc DMA-BUF compositor crashes"; elsewhere "blank surfaces and EGL/DMABUF crashes" |
| Effect | Web content is not handed to the compositor as GPU buffers. PineCloud and PineWhatsApp also request hardware acceleration "always", which the override defeats (to confirm by experiment). |
| Counter-example | PineClock's globe view requests hardware acceleration and does **not** set the override. Whether it is stable is the first thing to check: if it is, the fault depends on content or app set-up, not on the stack as a whole. |
| No record of the fault | There is no saved backtrace, compositor log or reproducer for the original crash. |
| Related | A PineIDE crash is under investigation separately; a core dump is available. It may or may not share a cause. |
| Renderer | GTK uses its OpenGL renderer; there is no Vulkan driver for this GPU. |
| GPU frequency | `simple_ondemand` governor, capped by the thermal fault in finding A |

### 3.3 Work packages

**11a. Reproduce and classify (no root).** Build a minimal WebKitGTK test window
with the override removed and a page that scrolls, animates and plays video. Run
it until it fails. Record which of three things happens, because each has a
different owner:

| Symptom | Likely layer | What to capture |
|---|---|---|
| The app crashes | WebKit or Mesa/Panfrost | `coredumpctl` backtrace |
| The whole session restarts | phoc / wlroots | phoc's log and core dump |
| Blank or stale surface, nothing crashes | Buffer format negotiation | `WAYLAND_DEBUG=1` trace of the buffer exchange |

**11b. Narrow it down with switches WebKit already has.** The installed WebKit
build recognises these variables; each isolates one part of the path:

| Variable | What it tests |
|---|---|
| `WEBKIT_DMABUF_RENDERER_FORCE_SHM=1` | Keeps GPU rendering, passes frames through shared memory. If stable, it is a better interim setting than the current override. |
| `WEBKIT_DMABUF_RENDERER_DISABLE_GBM=1` | Changes how buffers are allocated |
| `WEBKIT_DMABUF_RENDERER_BUFFER_FORMAT=…` | Forces a buffer format; tests the theory that a compressed or unusual format is negotiated that the display path cannot show |
| `WEBKIT_DISABLE_DMABUF_ATLAS=1` | Rules out one WebKit optimisation |

The exact behaviour of each should be confirmed against the WebKit 2.54 source
before conclusions are drawn.

**11c. Fix at the right layer.** Depending on 11a/11b: report or patch format
negotiation in phoc/wlroots, a Panfrost driver fault, or settle on a documented
WebKit setting. Test newer phoc, wlroots and Mesa from Mobian staging or
backports before writing any patch; the fault may already be fixed.

**11d. Put the setting in one place.** Today three apps each set the variable. A
shared helper (one function, one comment, one place to remove it) makes the
eventual removal a one-line change.

**11e. GPU frequency behaviour.** After project 4 lands, record GPU frequency
residency during scrolling with `ppp_power.py`, and tune the governor only if the
data shows slow ramp-up.

### 3.4 Acceptance criteria

| Measure | Today | Target |
|---|---|---|
| Apps running with the override | 3 | 0, or 1 documented setting with a known cause |
| Crash-free run of the 11a test page | Unknown | 2 hours |
| CPU load while scrolling a long page | Not yet recorded | Recorded before and after; lower |
| GPU frequency ceiling when warm | 297–600 MHz at 58 °C | Full range below the control temperature |

### 3.5 Risks and effort

- The crash may be rare; reproduction could take longer than the fix.
- A fix in phoc, wlroots or Mesa has to be carried locally until upstream
  releases it.
- 11a and 11b need a few days and no kernel work. 11c is open-ended.

---

## 4. Progress log

### 4.1 Project 1: power measurement harness

**Done**

| Item | Location |
|---|---|
| Logger and report tool, standard library only, no root | `pinephonepro-apps/tools/ppp_power.py` (471 lines) |
| Unit tests for the analysis code: 8 tests, all pass | `pinephonepro-apps/tools/tests/test_ppp_power.py` |
| Recorded runs (CSV samples and JSON summary) | `~/.local/share/ppp-power/` |

**What it records.** Battery voltage, current and power; charge level; USB
state; CPU and GPU temperature; GPU frequency and cap; backlight; modem USB
power state; CPU load; thermal throttling. Over the run it also totals time per
CPU frequency, idle-state use, frequency switches, interrupts per source and
context switches. It detects suspend periods and estimates suspend current from
the charge-level change.

**Use**

```sh
cd ~/pinephonepro-apps
python3 tools/ppp_power.py snapshot                       # one reading
python3 tools/ppp_power.py log -s idle-screen-on -d 600   # 10-minute scenario
python3 tools/ppp_power.py report                         # compare recorded runs
python3 -m unittest tools/tests/test_ppp_power.py         # tests
```

**Runs so far (both on a charger, during a development session)**

| Run | Length | CPU load | Max CPU / GPU temp | Throttled | PMIC bus interrupts |
|---|---|---|---|---|---|
| `dev-session-on-charger` | 90 s | 35 % | 67.8 / 66.1 °C | 56.5 % of samples | 750 /s |
| `charger-attached-trace` | 20 min | 21 % | 67.8 / 66.7 °C | 33.2 % of samples | 870 /s |

The throttling and interrupt figures are valid. The **power figures from these
runs are not**: the phone was on a charger and the battery current reading is
itself in doubt (section 5.2).

**Not done**

- Baseline runs on battery: idle with screen on, suspend overnight, video,
  browsing, camera preview. These are the reference for every later change.
- Battery current accuracy depends on project 2.

### 4.2 Project 5: own kernel pipeline

**Done**

| Item | Location |
|---|---|
| Scripts, patch queue, config fragments, instructions | `pinephonepro-apps/kernel/` (see its `README.md`) |
| Build tools unpacked without root (flex, bison, bc, m4) | `~/src/kbuild-tools/` |
| Development tree: Mobian `mobian-6.18` at 6.18.66-1 with its 104 patches applied | `~/src/rockchip-linux/` (branch `ppp-dev`) |
| Patch 0001: thermal budgets, GPU switch-on trip, sense resistor value | `kernel/patches/` |
| Patch 0002: USB suspend workaround, now logging the error it ignores | `kernel/patches/` |
| Required config: vendor RK818 driver off, new driver as a module | `kernel/config/10-rk818-power.config` |
| Optional config: tickless idle, TEO, schedutil default, 8 CPUs, huge pages on request, zstd modules | `kernel/config/20-phone-tuning.config` |

**Verified on the phone**

| Check | Result |
|---|---|
| `apply.sh` on a clean tree, and again on the result | Applies; second run changes nothing |
| `compile-test.sh`: unit tests, driver compile with extra warnings, style check, device tree | All pass, about 1 minute |
| Compiled device tree contains the new budgets, trip and sense resistor value | Yes |
| `build.sh --prepare-only`: clone, Mobian patches, our patches, config, version `6.18.66-1+ppp1` | Completes |
| Both config fragments take effect in the final kernel configuration | Yes |

**Not done**

- A full package build. It takes hours on the phone; the intended route is a
  cross-build on a PC (15–30 minutes) with `./build.sh`.
- Install and boot.
- The optional tuning options are unmeasured. Build without them first.
- A 2 GB prepared tree was left in `~/src/ppp-kernel-build/` by the test above;
  it can be deleted.

### 4.3 Project 2: RK818 driver

**Done**

| Item | Location | Size |
|---|---|---|
| Charge estimator, no hardware access | `kernel/rk818-power/rk818_gauge.c`, `.h` | 395 + 111 lines |
| Hardware driver | `kernel/rk818-power/rk818_power_drv.c` | 1,481 lines |
| Estimator test suite with a simulated battery | `kernel/rk818-power/tests/test_gauge.c` | 596 lines |
| Build hooks | `kernel/rk818-power/Kbuild.snippet`, `Kconfig.snippet` | |

It replaces `rk818_battery.c` (3,752 lines) and `rk818_charger.c` (721 lines).

**Verified**

| Check | Result |
|---|---|
| Unit tests | 14 tests, 1,243 checks, 0 failures, built with `-Wall -Wextra -Werror` and the undefined-behaviour sanitiser |
| Compile against Mobian 6.18.66 with `W=1` | No warnings |
| `checkpatch --strict` | 0 errors, 0 warnings |
| Module links; every kernel symbol it uses is exported | Yes |

**Not verified:** anything on hardware. See section 5.9 for the open questions
and 5.10 for the bring-up checklist.

### 4.4 Measurements with root access, 2026-12-06

Root access was given for measuring. Everything below was read-only apart from
brief backlight changes, which were restored.

**Chip registers (on battery)**

| Register | Value | Meaning |
|---|---|---|
| 0xA0 status | 0x84 | Battery present, charger off, no USB |
| 0xA1 input control | 0xF0 | Input current limit 450 mA |
| 0xA3 charge control 1 | 0xD1 | Charging enabled, 4.30 V, current setting 1 (nominal 1.2 A) |
| 0xA4 charge control 2 | 0x0A | Termination setting 0 (nominal 100 mA) |
| 0xD2–D3 total offset | 2343 | = chip offset + board offset |
| 0xDD–DE chip offset | 2097 | |
| 0xED board offset | **246** | Expected 23–42: current reads about 0.64 A too negative |

**Discharge on battery** (screen on at 31 % brightness, Wi-Fi and modem on, a
remote development session running, CPU at 59–67 °C and thermally throttled
throughout). "Corrected" adds 0.643 A to the reported current.

| CPU load | Reported | Corrected | Corrected power |
|---|---|---|---|
| Below 15 % | 1.54 A | 0.89 A | 3.4 W |
| 15–40 % | 1.90 A | 1.26 A | 4.7 W |
| 40 % and above | 2.19 A | 1.54 A | 5.7 W |
| Whole 4-minute run (mean load 49 %) | 1.96 A | 1.32 A | 4.9 W |

- At the corrected mean the battery lasts about 2.3 hours under this workload;
  the gauge's own figures imply 1.5 hours.
- The absolute figures carry about ±0.03 A from the reference offset, plus the
  unverified assumption that the board matches the reference. Differences
  between rows do not depend on the offset.
- Battery plus wiring resistance from voltage sag: about 0.2 Ω.
- With all six cores loaded the CPUs ran at 504 / 600 MHz: the thermal fault
  (finding A) caps full-load speed at roughly half of maximum.
- Not obtained: a true idle figure (the session itself kept the phone busy and
  swapping) and the backlight's share (too small to resolve against that noise).
- Run file: `~/.local/share/ppp-power/20261206-171315-idle-screen-on-battery.*`

**Charging** (5 V / 3 A USB-C source; the owner reported 9 W, taken here to be an external meter reading, to be confirmed)

| Register while charging | Value | Meaning |
|---|---|---|
| 0xA0 status | 0xB7 | Charging (constant-current / constant-voltage state), USB present; input voltage limiting off |
| 0xA1 input control | 0xFB | Input current limit 3.0 A |
| 0xA3 charge control 1 | 0xD1 | 4.30 V, current setting 1 (nominal 1.2 A): unchanged |

| Condition | Gauge reports | Corrected current into battery | Power into battery |
|---|---|---|---|
| Plug-in step (battery current before → after) | −1.72 A → +0.27 A | −1.08 A → +0.92 A | |
| Light load, phone cool | +0.24 A | +0.89 A | 3.7 W |
| Light load, phone warm (66 °C), 4 cycles | +0.03 to +0.14 A | +0.62 to +0.78 A | 2.6–3.3 W |
| All six cores loaded, 4 cycles | −0.21 to −0.35 A | +0.29 to +0.43 A | 1.2–1.8 W |

- **The battery charges at roughly 0.6–0.9 A, a third of what the source can
  supply.** The plug-in step of about 2.0 A is independent of the offset error.
- **Charging is limited at the input, not by the charge-current setting.** When
  the system draws more, the battery gets correspondingly less. Total intake
  stays near the reported 9 W although the limit is set to 3 A (15 W) and input voltage
  limiting is off. What holds it at 9 W is not yet known: the cable or source
  sagging, or the chip's thermal regulation. The meter's volts and amps, idle
  and under load, would tell.
- **If the 9 W is an external reading, it supports the offset correction.** 9 W in, about 3.4 W for
  the system and 3.3–3.7 W into the battery is 75–79 % efficiency. Taking the
  gauge at face value gives 49 %, which is not plausible.
- **Open question 1 in section 5.9 is not settled.** Because the input is the
  limit, the charge-current setting was never reached, so this test cannot show
  whether settings double with the 10 mΩ resistor. It needs a source the phone
  can draw more from, or a deliberately lowered setting.
- The vendor driver reported **"Discharging" while the battery was charging**,
  whenever the true charge current was below 0.64 A.
- During boot the battery sagged to 3.49 V at about 63 % charge (reported
  current −3.0 A), close to the 3.4 V low-voltage threshold. With about 0.2 Ω
  of battery and wiring resistance, heavy load at a lower charge level can trip
  it.
- Log of the first plug-in: `~/.local/share/ppp-power/20261206-172816-charge-plug-in-1s.csv`

**Design point raised for the new driver.** It turns input voltage limiting off,
as the current driver does. If the 9 W ceiling turns out to be a sagging source,
enabling the limit is the correct protection and should be reconsidered.

---

## 5. RK818 driver rewrite: review notes

### 5.1 Summary for the reviewer

The RK818 chip charges the battery and measures it. Mobian's kernel drives it
with two files: a small charger driver and a 3,752-line fuel gauge taken from
Rockchip's vendor kernel, whose own maintainer comment reads "Some poor soul
will have to understand and clean up the BSP battery driver".

The rewrite is one driver in two layers:

```
rk818_power_drv.c   hardware: registers, calibration, charger set-up,
                    interrupts, sysfs properties, suspend, debugfs
        │  one sample every 5–10 s (charge counter, voltage, current, charger state)
        ▼
rk818_gauge.c       pure arithmetic: sample in, charge level and status out
                    (no kernel or hardware dependencies; tested in user space)
```

The split is the main design decision. The estimator is where the vendor driver
goes wrong, and it is now small enough to read in one sitting and can be tested
on a PC against a simulated battery.

**Suggested reading order:** `rk818_gauge.h` (the interface, 111 lines) →
`tests/test_gauge.c` (what behaviour is promised) → `rk818_gauge.c` →
`rk818_power_drv.c`, starting at `rk818_charger_init`, which is the
safety-relevant part.

### 5.2 Evidence from this phone

A 20-minute trace (241 samples, 5 s apart) on a 5 V / 3 A charger, vendor driver:

| Observation | Value |
|---|---|
| Reported status and level | "Full", 100 %, for the whole run |
| Reported current | Never positive. 25 % of samples near −96 mA at 4.280 V; 75 % near −776 mA at 4.140 V |
| Reported current summed over the run | −202 mAh, about 7 % of capacity |
| Battery voltage corrected for load, by quarter | 4292, 4295, 4306, 4299 mV: flat |

A battery that had really lost 7 % of its charge would show a clearly lower
resting voltage. It did not, so the reported current cannot be the true battery
current. The most likely cause is a zero-offset error of several hundred
milliamps: the vendor driver re-zeroes its current measurement by itself
whenever the charger reports "finished", assuming no current is flowing, and the
stored offset can represent an error up to about 770 mA.

**Confirmed on 2026-12-06 by reading the chip's registers.** The board offset
register (0xED) holds 246. The value measured on a PinePhone Pro by the Mobian
kernel maintainer is 23, and the vendor default is 42. One step is 3.012 mA, so
every current reading is about **0.64 A too negative** (0.61–0.67 A depending on
which reference is right for this board). The input current limit register read
450 mA, which explains how the bad value arose: with the input limited to about
2 W, the battery was supplying the rest of the load at the moment the vendor
driver assumed zero current and re-zeroed.

Consequences seen the same day, on battery: the reported level fell from 99 % to
66 % in 25 minutes, and the level is still plausible only because it started
about 9 points too high and falls too fast. Section 4.4 has the measurements.

> **Correction.** An earlier summary of this trace said the battery was
> "discharging at about 0.77 A while on the charger". The data does not support
> that as a statement about the battery; it supports "the gauge reports
> −0.77 A, and that reading is not credible".

Whichever explanation holds, "Full, 100 %" with a reported steady discharge is
wrong, and it is the behaviour the first regression test targets.

### 5.3 Faults in the vendor driver and what replaces them

| # | Vendor behaviour | Effect | New behaviour |
|---|---|---|---|
| 1 | Status is "Full" whenever the level is 100; while the charger says "finished" the charge counter is pinned at full | Level stays at 100 % while the battery drains on a weak or busy charger | "Full" is set once, at the moment the charger finishes with the battery at full voltage. Sustained discharge on USB is reported as discharging |
| 2 | Re-zeroes the current measurement automatically when the charger says "finished" | Can store a large wrong offset; every later current and charge reading is biased | Never automatic. Implausible stored offsets are rejected at start-up. A manual, bounded calibration is available in debugfs |
| 3 | Treats the battery as "resting" below 300 mA | Voltage-based corrections taken under load are off by about 45 mV | Threshold 80 mA; rest readings are ignored while charging |
| 4 | Reports a fixed 20.0 °C battery temperature | Looks like a sensor; a thermal zone is built on it | No temperature property until a real sensor is confirmed |
| 5 | "Charge counter" property is the number of times charging started | Meaningless to user space | Standard properties with standard meaning |
| 6 | Low-battery interrupt handler only prints | 4,397 interrupts in one boot | Interrupt is masked after firing and re-armed above 3.55 V or when USB is present |
| 7 | Charger and gauge drivers both write the charge-termination mode, with different values | Result depends on probe order | One driver owns every register |
| 8 | No handling of plug, unplug or charge-finished interrupts | State changes are seen up to a poll period late | Handled; an update follows immediately |
| 9 | Registers read one byte per transfer | High interrupt rate on the PMIC bus | Multi-byte values read in one transfer |

### 5.4 The estimator (`rk818_gauge.c`)

The chip's charge counter is the primary measure. Counters drift, so three
events correct it:

| Anchor | Condition | Action |
|---|---|---|
| **Full** | Charger state changes to "finished", USB present, voltage within 100 mV of the charge voltage | Counter set to the full capacity; display jumps to 100 % |
| **Rest** | The chip latched a resting voltage (current below 80 mA for 8 minutes), not charging | Voltage looked up in the battery's voltage-to-charge table. If the counter differs by more than the table's uncertainty there (20 mV divided by the local slope, limited to 1–15 %), move it toward the table value by at most 8 % per event |
| **Empty** | Voltage at or below the minimum for 3 samples in a row | Counter set to zero. Below 10 %, a load-corrected voltage estimate pulls the counter down by at most 1 % per 20 s when the counter is more than 5 % too high |

**Capacity learning.** A rest reading at or below 60 % with a tight tolerance
starts a measurement; the next "Full" event ends it. Measured capacity is the
charge counted between the two, scaled to a full cycle. The stored capacity
moves halfway toward the measurement, by at most 3 % of design capacity per
cycle, and stays within 50–110 % of design. A measurement is dropped after 48
hours or if anything else rewrote the counter in between.

**Status.** Charging, discharging, full or not charging, from the charger state
and the measured current. If the battery supplies more than 100 mA for 3
samples while USB is attached, status becomes "discharging"; it clears after 3
samples above −20 mA.

**Displayed level.** Follows the estimate by at most 1 % per sample plus 1 %
per minute, is held at 99 % while still charging, and reaches 100 % or 0 % only
at the full or empty anchor.

**Recharge.** When the charger has finished, USB is still attached and the level
has fallen to 94 %, the estimator asks the hardware layer to restart charging.

All limits are named constants at the top of `rk818_gauge.c`. They are
engineering choices, not measured values, and are the natural thing for a
reviewer to challenge.

### 5.5 The hardware layer (`rk818_power_drv.c`)

**Charger set-up (`rk818_charger_init`), the safety-relevant part.**

| Setting | Value | Source |
|---|---|---|
| Charge voltage | 4.30 V, never above the device-tree maximum (4.35 V) | Device tree `bat` node |
| Charge current | Highest setting not above the device-tree maximum (1.5 A); if none qualifies, the lowest setting and a warning | Device tree |
| Termination current | From the device tree (150 mA); analog termination | Device tree |
| Input current limit | Follows the USB-C controller's negotiated current; minimum 500 mA; the 80 mA setting is never used; the bootloader's limit is kept until the first negotiation result | Runtime |

**Charge current and the sense resistor.** The chip's current settings are
defined for a 20 mΩ sense resistor. This board has 10 mΩ. If the chip regulates
the voltage across that resistor, as its measurement side does, every setting
delivers twice its nominal current here. The driver assumes this is so, which
makes the lowest setting 2.0 A, above the 1.5 A limit; it therefore selects the
lowest setting and logs a warning. If the assumption is wrong, the same setting
gives 1.0 A and charging is merely slower. Either way the result is at or below
what the vendor charger driver sets today. A device-tree flag,
`rockchip,charge-current-unscaled`, turns the assumption off once measured.

**Calibration.** Voltage uses the chip's two factory calibration points, with a
nominal fallback if they are implausible. The current zero offset is the chip's
own offset plus a board value stored in a spare register; values outside 1–64
are replaced by 23, the figure measured on a PinePhone Pro by the Mobian kernel
maintainer.

**Start-up.** The driver keeps the counter, level and learned capacity found in
the chip's spare registers, in the vendor driver's format. It discards them and
starts from the power-on voltage if the chip reports that the battery was
reconnected or the stored values are implausible. If the phone was off for at
least 30 minutes, the power-on voltage is used as a first rest reading.

**Sampling.** Every 10 s, or 5 s on USB, on a queue that does not wake an idle
CPU and is frozen in suspend. One final sample is taken on the way into suspend;
a failure there never blocks suspend. State is saved to the chip on shutdown.

**Diagnostics** (root): `/sys/kernel/debug/rk818-power/state` shows decoded
state and raw registers; writing to `calibrate_zero` in the same directory runs
the manual zero calibration (charging paused, USB attached, bounded range,
restored afterwards).

### 5.6 What changes for user space

| Item | Before | After |
|---|---|---|
| Power supply names | `rk818-battery`, `rk818-usb` | Unchanged |
| Device-tree binding | `rockchip,rk818-charger` | Unchanged; one new optional property for the sense resistor |
| "Full" | Level-based, sticky | Event-based; can return to "discharging" on USB |
| Battery temperature | Constant 20.0 °C | Absent |
| Thermal zones | `rk818-battery` is zone 0, CPU 1, GPU 2 | Battery zone gone: **CPU 0, GPU 1**. Anything addressing zones by number must be updated, including `/etc/tmpfiles.d/pinephonepro-thermal-vm.conf` and SETUP_AND_TUNING §2.7 |
| Charge control | None | `charge_behaviour` (auto / inhibit-charge), writable charge current and voltage within device-tree limits |
| Empty battery | | Reports level 0 and capacity level "critical"; powering off is left to user space (UPower), as before |
| `patches/rk818_battery.patch` in the repository | Applied to the vendor driver | Obsolete |

### 5.7 Compatibility and rollback

- State in the chip stays in the vendor format, so booting an older kernel with
  the vendor driver (the installed 6.12 kernel, or 6.18.7 reinstalled) continues
  from sensible values.
- The driver is built as a module so that it can be kept from loading
  (`modprobe.blacklist=rk818-power` on the kernel command line). Without it the
  chip keeps charging with its current settings but no battery level is reported.
- The new package has the same name and kernel release as the installed one and
  replaces it. Keep the 6.18.7-1 package file to reinstall. The 6.12 kernel
  remains in the boot menu, but choosing it at boot needs a serial console; the
  practical fallback is to boot from an SD card and edit
  `/boot/extlinux/extlinux.conf`. **Have that SD card ready before installing.**

### 5.8 Test evidence

`make -C kernel/rk818-power/tests` runs the estimator against a simulated
battery (set capacity, the phone's voltage table, 150 mΩ internal resistance,
optional counter error).

| Test | What it proves |
|---|---|
| ocv lookup, init validation | Table interpolation and input checking |
| discharge tracks charge | Level follows a plain discharge |
| **done then drain on USB** | After "Full", a sustained drain on USB lowers the level and reports discharging. Regression test for section 5.2 |
| done at low voltage is not full | A "finished" signal at low voltage is ignored |
| rest anchor | A resting voltage corrects a wrong counter, within the step limit |
| empty anchor, low-voltage convergence | Level reaches 0 at minimum voltage and does not overstate near empty |
| capacity learning, capacity bounds | An aged 2,400 mAh cell is learned to within 6 %; learning stays within limits |
| smoothing | The displayed level never jumps except at full and empty |
| drain hysteresis | Status does not flicker around the threshold |
| counter bounds | Counter stays within 0 and capacity |
| ten days with a drifting counter | With a 4 % counter error over ten days of cycles, level error stays within 4 % |

The tests cover the estimator only. The hardware layer has been compiled and
read, not executed.

### 5.9 Open questions for hardware bring-up

| # | Question | How to answer | If the assumption is wrong |
|---|---|---|---|
| 1 | Do charge-current settings double with the 10 mΩ resistor? | Measure charge current with a USB power meter at a known setting | Set the device-tree flag; charging was slower than intended, not unsafe |
| 2 | Is the current zero offset right (23)? The stored 246 is confirmed wrong and will be rejected by the new driver | Read `state`; run `calibrate_zero` with a full battery on a charger | Offset is corrected and stored |
| 3 | Does the chip restart charging by itself after it finishes? | Leave on a charger for a day, watch level and state | The driver's restart request (at most every 10 minutes) covers it; confirm it works |
| 4 | Is a temperature sensor wired to the chip? | Compare the raw sensor reading in `state` cold and warm | Add a temperature property in a later version |
| 5 | Is 80 mA the right rest threshold for this phone's suspend current? | Check after a night in suspend whether rest readings arrive | Adjust the constant |
| 6 | Does the PMIC bus interrupt rate drop? | `ppp_power.py` before and after | Find the other source |

### 5.10 Bring-up checklist

Before installing:

1. Record the current registers (first command in section 6) and a 20-minute
   `ppp_power.py` run on battery.
2. Prepare the SD-card fallback and keep the 6.18.7-1 package file (section 5.7).
3. Build without `--tuning`, so only the driver and device tree change.

First boot:

4. `cat /sys/class/power_supply/rk818-battery/uevent`: level and voltage
   plausible, status matches reality.
5. `sudo cat /sys/kernel/debug/rk818-power/state`; check the kernel log for
   warnings from `rk818-charger`.
6. Plug and unplug the charger: status changes within a second.
7. Measure charge current with a USB power meter (question 1). **Do not leave
   the phone charging unattended until this is done.**
8. Update the thermal settings that address zones by number (section 5.6).

Over the following days:

9. One full charge, one discharge to below 20 %, one night in suspend, one day
   on a charger. Compare level against voltage at rest each time.
10. Record the same `ppp_power.py` scenarios as in step 1 and compare.

---

## 6. Actions that need root

None of these could be done in the working session; each is quick.

| # | Purpose | Command |
|---|---|---|
| 1 | Done 2026-12-06 (section 4.4). Settle the battery-current question | `sudo cat /sys/kernel/debug/regmap/0-001c/registers \| grep -E '^(a0\|a1\|a3\|a4\|a5\|d2\|d3\|dd\|de\|ed):'` |
| 2 | Fix finding A on the running kernel, no rebuild (untested) | `sudo cp ~/pinephonepro-apps/kernel/udev/61-pinephonepro-thermal-budget.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger -s thermal` then check `grep . /sys/class/thermal/thermal_zone*/sustainable_power` |
| 3 | Find the 31 s boot stall | `sudo journalctl -b -u NetworkManager -o short-monotonic` |
| 4 | Install a built kernel | `sudo dpkg -i linux-image-6.18-rockchip_6.18.66-1+ppp1_arm64.deb` after section 5.10 steps 1–3 |

Notes on action 2: it raises the budgets to 1,200 mW (CPU) and 800 mW (GPU),
which are starting values. On the current device tree the GPU will still be
limited somewhat at every temperature, because its zone has a single trip point;
patch 0001 fixes that properly. To undo, delete the rules file and reboot.

**Decisions waiting for the owner**

- Where to do the first full kernel build (a PC is strongly preferred).
- Whether to commit `tools/` and `kernel/` to the repository; nothing has been
  committed.

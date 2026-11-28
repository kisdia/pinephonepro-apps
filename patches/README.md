# PinePhone Pro Battery & Suspend Kernel Patches (`patches/`)

This directory archives and critically evaluates the two experimental kernel patches applied to Mobian's `6.18-rockchip` (`6.18.7-1`) kernel for the PinePhone Pro:

- [`dwc3_core.patch`](dwc3_core.patch) — USB DWC3 controller suspend error bypass
- [`rk818_battery.patch`](rk818_battery.patch) — RK818 fuel-gauge SoC & status reporting workaround

> **Note:** Pre-built `.deb` packages are intentionally not committed to Git. Use the build instructions below to compile from Mobian's `rockchip-linux` tree, or install the release `.deb` alongside stock `6.12-rockchip` so U-Boot keeps `6.12` as a fallback entry.

---

## 1. Battery-Life Impact Assessment

Live hardware telemetry captured on this PinePhone Pro (`rk818-battery` on stock `6.12.51-1` before rebooting into `6.18.7-1`) confirms the core fuel-gauge symptom described by the patch author:

- **Under load discharging** (`-1361 mA` draw, `3.642 V` under load): kernel `dmesg` reported `dsoc=49, rsoc=80` (`31` percentage points lower on `dsoc`).
- **Under CV charging** (`+575 mA` to `+596 mA` taper at `4.233–4.256 V`, `ov=4138 mV`): `dmesg` reported `dsoc=68..69, rsoc=100, cap=2708/2708 mAh` (`31–32` percentage points lower on `dsoc`, even though full coulomb capacity `2708 mAh` had already been reached).

### What Each Patch Actually Improves

1. **`dwc3_core.patch` (Genuine Hardware Power Savings)**
   - **What it does:** Works around a Linux 6.12.36+ `drivers/usb/dwc3/core.c` PM regression where `dwc3_gadget_suspend(dwc)` returns a non-zero error (`-EBUSY` / runtime PM state mismatch) and aborts `dwc3_suspend_common()`, preventing the RK3399 USB3/OTG controller (`dwc3`) from suspending cleanly and blocking system-wide `deep` sleep.
   - **Battery impact:** **High positive impact on standby battery life**, provided auto-suspend is enabled (`sm.puri.phosh enable-suspend true` and `mem_sleep=deep`). Without clean `deep` suspend, the SoC stays awake drawing ~200–400 mA continuously rather than tens of milliamps in deep sleep.

2. **`rk818_battery.patch` (Usable Capacity / Reporting Accuracy, Not Lower Draw)**
   - **What it does:**
     - Comments out `rk818_bat_relax_vol_calib(di)` during sleep resume recalibration (`line 2225`).
     - Reports `di->rsoc` (raw coulomb counter SoC) instead of `di->dsoc` (filtered/display SoC) for `POWER_SUPPLY_PROP_CAPACITY` (`line 2915`).
     - Sets `POWER_SUPPLY_STATUS_FULL` when `di->rsoc == 100` instead of `di->dsoc == 100` (`line 2927`).
   - **Battery impact:** This patch does **not** reduce instantaneous milliamps drawn by the SoC, display, or modem. Instead, it prevents `dsoc` from artificially diving to `0%` while `rsoc` still has ~25–35% charge left (which would otherwise trigger premature UPower/systemd critical-battery shutdowns or force emergency throttling). That explains anecdotal reports of light browsing doubling from ~1.5 h to >3 h: you recover the stranded bottom ~30% of the physical battery rather than drawing half the power.

---

## 2. Critical Engineering Assessment & Recommended Improvements

While both patches make daily use substantially better than unpatched kernels, **both are coarse hacks** that directly explain the known instability/quirks reported with this build:

### A. Critique of `dwc3_core.patch`

Current patch (`drivers/usb/dwc3/core.c`):
```c
ret = dwc3_gadget_suspend(dwc);
//if (ret)
//	return ret;
synchronize_irq(dwc->irq_gadget);
dwc3_core_exit(dwc);
```

- **Flaw — Unconditional Error Suppression:** Ignoring every non-zero return value from `dwc3_gadget_suspend(dwc)` unconditionally calls `synchronize_irq()` and tears down the DWC3 core clocks/PHYs (`dwc3_core_exit()`) even when an active USB gadget/Type-C transfer or EP0 request is still mid-flight. Calling `synchronize_irq()` or gating clocks while gadget DMA/IRQs or host Type-C role transitions are unresolved is a classic cause of **random suspend hangs, unrecoverable SoC lockups, and high-heat battery drain in sleep**.
- **Recommended Improvements:**
  1. Log the actual failure (`dev_warn(dwc->dev, "dwc3_gadget_suspend failed (%d); forcing disconnect\n", ret);`) so `dmesg` reveals which error occurred (`-EBUSY`, `-ESHUTDOWN`, etc.).
  2. Fix the root cause cleanly instead of silencing the return code: only force `dwc3_core_exit()` when no USB data session is active (`!dwc->connected`), or perform a clean `dwc3_gadget_pullup(false)` / stop queued EP0 work (`dwc3_ep0_out_start` / gadget reset guard) and retry `dwc3_gadget_suspend(dwc)` once before shutting down the core.
  3. Audit RK3399 PinePhone Pro Type-C (`fusb302` / `tcpm` + `phy-rockchip-typec`) suspend ordering so `dwc3` does not race USB role switching during S3 entry.

### B. Critique of `rk818_battery.patch`

Current patch (`drivers/power/supply/rk818_battery.c`):
1. `//rk818_bat_relax_vol_calib(di);`
2. `val->intval = di->rsoc;`
3. `else if (di->rsoc == 100) val->intval = POWER_SUPPLY_STATUS_FULL;`

- **Flaw 1 — Disabling OCV Relax Calibration Entirely:** Commenting out `rk818_bat_relax_vol_calib(di)` removes open-circuit voltage drift correction after sleep. Small RK818 ADC offset errors (`ioffset`/`coffset`/`poffset`) accumulate over days of suspend/discharge, directly causing the reported symptoms: **wrong percentage after overnight suspend**, **gauge stuck at 87%**, and **frozen percentage during discharge**.
- **Flaw 2 — Premature `STATUS_FULL` While Still Charging:** Reporting `POWER_SUPPLY_STATUS_FULL` as soon as `di->rsoc == 100` fires prematurely during the Constant-Voltage (CV) saturation tail. On this hardware telemetry showed `rsoc=100` while current was still `+575..596 mA` (`st=cc cv`), long before `POWER_SUPPLY_CHARGE_TERM_CURRENT` (`100 mA`) termination is reached — leaving ~5–8% of top-end capacity uncharged if the user unplugs on "Full" and contributing to the gauge looking stuck/late on unplug.
- **Flaw 3 — Raw `rsoc` Jitter Under Heavy Load:** Switching directly from `dsoc` to raw `rsoc` omits Rockchip's smoothing/hysteresis; under camera + LTE + GPU spikes (~1.5–2 A) raw voltage sag isn't IR-compensated unless calibrated properly.
- **Recommended Improvements:**
  1. **Re-enable gated OCV relax calibration:** Keep `rk818_bat_relax_vol_calib(di)`, but gate it strictly on genuine rest (`sleep_sec >= 1800` and low resting current `abs(di->current_avg) < 50`), clamp single-resume SoC jumps to `±5%–10%`, and fix any bad `ocv_table` voltage-to-SoC interpolation in the DT/driver rather than deleting OCV calibration.
  2. **Tie `STATUS_FULL` to Charge Termination, Not `rsoc == 100`:** Only report `POWER_SUPPLY_STATUS_FULL` when `di->charge_status == CHARGE_FINISH` (or `di->dsoc == 100` **and** `rk818_bat_get_charge_state(di) == false` / `current_avg <= term_current`), eliminating false "Full" status during `cc cv`.
  3. **Fix Root-Cause `dsoc` Drift & Charger Current Negotiation:** Audit why `dsoc` stalled ~30% below `rsoc` (`rk818_bat_dsoc_algo` / `cap_per_sec` accumulator & `ocv_table` + `bat_res_up` internal resistance in `rk3399-pinephone-pro.dts`) and add IR-compensated open-circuit voltage (`V_ocv = V_now - I_now * R_int`) so capacity stays monotonic without jumping under load.

---

## 3. Rebuilding From Source

```bash
git clone -b mobian-6.18 https://salsa.debian.org/Mobian-team/devices/kernels/rockchip-linux.git pinephonepro-linux
cd pinephonepro-linux
dpkg-source --before-build .
git apply ../patches/*.patch
dpkg-buildpackage -Pcross,nocheck -uc -us -b -aarm64 -nc
```

## 4. Installing & Rolling Back Safely

Because `u-boot-menu` keeps multiple kernel versions installed cleanly, install the built `.deb` alongside your existing `6.12-rockchip` kernel:

```bash
sudo dpkg -i linux-image-6.18-rockchip_*.deb
sudo u-boot-update
```

After rebooting, verify the running kernel and RK818 readings:

```bash
uname -r
cat /sys/class/power_supply/rk818-battery/uevent
dmesg | grep -i rk818-bat | tail -n 10
```

To roll back to `6.12-rockchip` at any time: pick `6.12-rockchip` from the U-Boot boot menu, or remove the `6.18` package (`sudo apt remove linux-image-6.18-rockchip && sudo u-boot-update`).

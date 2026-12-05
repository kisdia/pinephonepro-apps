# PinePhone Pro Kernel & Driver Battery / Speed Optimization Review

Hardware baseline audited on **PinePhone Pro (`RK3399S`, 4 GB LPDDR4, `Panfrost` Mali-T860)** running `Linux 6.18-rockchip` (`6.18.7-1 SMP PREEMPT aarch64`).  
Runtime-tunable optimizations below are integrated directly into **PineDoctor** (`pinedoctor/`) under the **Kernel** (`kernel`) and **Thermal** (`thermal`) categories so they can be audited and applied safely with one tap (via persistent `/etc/tmpfiles.d/`, `/etc/sysctl.d/`, and `/etc/udev/rules.d/` configs).

---

## 1. Already Well-Tuned Baseline Features

No changes needed on these subsystems:

| Subsystem | Observed State | Why Keep As-Is |
| :--- | :--- | :--- |
| **Deep Sleep (`mem_sleep`)** | `s2idle [deep]` | True S3 suspend via `dwc3_core.patch` cuts standby drain dramatically. |
| **CPUIdle (`cpuidle`)** | `WFI`, `cpu-sleep`, `cluster-sleep` active | RK3399 clusters power-gate cleanly between interactive bursts. |
| **Thermal Policy** | `power_allocator` on zones `0, 1, 2` | Smooth PID power budgeting avoids erratic clock cliffs from `step_wise`. |
| **ZRAM & Core VM** | `zram0` (`lz4`), `swappiness=100`, `vfs_cache_pressure=50`, `page-cluster=0` | Instant single-page decompression on 4 GB RAM without disk thrash. |
| **Wi-Fi (`brcmfmac`)** | `wlan0 Power save: on` | Lowers idle Wi-Fi beacon power draw. |
| **Net Queueing & Crypto** | `fq_codel` + `aes_ce_blk` / `ghash_ce` | Low bufferbloat and ARMv8 hardware AES/GHASH acceleration. |
| **EG25-G Modem USB** | `3-1` `power/control=on` (`81-modem-eg25-ppp.rules`) | Intentionally kept `on` to prevent USB autosuspend disconnects/crashes. |
| **RK3399S OPP Cap** | `policy0` max `1008 MHz`, `policy4` max `1500 MHz` | Protects against RK818 voltage droop / battery brownouts under peak burst. |

---

## 2. Runtime-Tunable Optimizations Added to PineDoctor

### A. Transparent Huge Pages (`always` → `madvise`) & MGLRU (`0x0001` → `0x0007`)
- **PineDoctor Check:** `kernel_thp_mglru` (`Kernel`)
- **Observed Live State:**
  - `/sys/kernel/mm/transparent_hugepage/enabled` = `[always] madvise never`
  - `/sys/kernel/mm/transparent_hugepage/defrag` = `always defer defer+madvise [madvise] never`
  - `/sys/kernel/mm/lru_gen/enabled` = `0x0001`
- **Impact (High — RAM, Speed & Battery):**
  - On a **4 GB** ARM64 phone backed by ZRAM, `THP=always` inflates anonymous mappings toward 2 MiB boundaries, periodically wakes `khugepaged` to collapse pages (CPU + battery wakeups), and degrades ZRAM compression efficiency (`4 KiB` pages compress significantly better than collapsed `2 MiB` pages).
  - Enabling all Multi-Gen LRU bits (`7` / `0x0007`) enables page-table walk & non-leaf aging alongside core MGLRU, making eviction smarter under browser/WebKit memory pressure.
- **Persistent Config Applied by PineDoctor:** `/etc/tmpfiles.d/pinephonepro-kernel-mm.conf` (`enabled=madvise`, `defrag=defer+madvise`, `lru_gen/enabled=7`).

### B. VM Watermark Boost (`15000` → `0`) & Dirty Writeback (`500` → `1500` cs)
- **PineDoctor Check:** `kernel_vm_writeback` (`Kernel`)
- **Observed Live State:**
  - `vm.watermark_boost_factor = 15000`, `vm.watermark_scale_factor = 10`
  - `vm.dirty_writeback_centisecs = 500` (5 s flush timer), `vm.dirty_expire_centisecs = 3000`
  - `/sys/block/zram0/comp_algorithm = [lz4] lz4hc zstd deflate`
- **Impact (Medium-High — App Responsiveness & Flash Battery):**
  - `watermark_boost_factor = 15000` causes `kswapd` reclaim storms during fragmentation/allocation bursts on 4 GB RAM, stuttering app launches. Setting `0` with `watermark_scale_factor = 125` keeps free headroom smooth.
  - Raising `dirty_writeback_centisecs` from `500` (5 s) to `1500` (15 s) batches small cache/SQLite dirty pages, cutting eMMC wakeups and flash wear.
  - **ZRAM tradeoff noted in PineDoctor:** `lz4` delivers the lowest latency and CPU/battery per page fault; switching `zram0` to `zstd` buys ~35% higher compression ratio if keeping more heavy WebKit apps open matters more than peak single-fault latency.
- **Persistent Config Applied by PineDoctor:** `/etc/sysctl.d/99-pinephonepro-kernel-opt.conf`.

### C. eMMC & SD Flash I/O Scheduler (`mq-deadline` → `none`, `read_ahead_kb` `128` → `256`)
- **PineDoctor Check:** `kernel_mmc_io` (`Kernel`)
- **Observed Live State:**
  - `mmcblk2` (eMMC) and `mmcblk1` (SD): `queue/scheduler = none [mq-deadline]`, `read_ahead_kb = 128`
- **Impact (Medium — Cold App Launch Speed & CPU Overhead):**
  - Single-queue `mq-deadline` adds kernel block-layer sorting/locking overhead with little benefit on flash storage. Switching to `none` eliminates scheduler CPU overhead, and `read_ahead_kb = 256` speeds up sequential shared-library & Rust/GTK4 binary cold loads.
- **Persistent Config Applied by PineDoctor:** `/etc/udev/rules.d/60-pinephonepro-mmc-io.rules`.

### D. CPU `schedutil` & Panfrost GPU Devfreq Rate Limiting (Curbs `i2c-0` IRQ Storms)
- **PineDoctor Check:** `cpu_governor` (`Thermal`)
- **Observed Live State:**
  - `policy0` & `policy4` `schedutil/rate_limit_us = 2000` (2 ms)
  - `/sys/class/devfreq/ff9a0000.gpu/polling_interval = 50` (50 ms)
  - `ff3c0000.i2c` (`rk818` PMIC + `syr827`/`syr828` CPU/GPU regulators) triggers high IRQ counts during frequent voltage transitions.
- **Impact (Medium — Battery Efficiency):**
  - Raising `policy0` `rate_limit_us` to `10000` (10 ms), `policy4` to `5000` (5 ms), and Panfrost `polling_interval` to `100` ms substantially trims micro-oscillations and I2C regulator transactions while preserving snappy interactive ramp-up on touch/scroll.
- **Persistent Config Applied by PineDoctor:** `/etc/tmpfiles.d/cpufreq-schedutil.conf`.

### E. IMU Sensor Polling Rate (`mpu6500`: `50 Hz` → `20 Hz`)
- **PineDoctor Check:** `kernel_sensor_irq` (`Kernel`)
- **Observed Live State:**
  - `/sys/bus/iio/devices/iio:device3` (`mpu6500`): `sampling_frequency = 50` (`available: 10 20 50 100 200 500`), generating continuous background IIO interrupts while screen is awake.
- **Impact (Medium — Awake Idle Battery):**
  - Lowering `sampling_frequency` to `20` Hz cuts continuous MPU6500 hardware interrupts by **60%** while keeping Phosh screen rotation smooth.
- **Persistent Config Applied by PineDoctor:** `/etc/udev/rules.d/60-pinephonepro-sensors.rules`.

---

## 3. Kernel Source, Driver & Mount-Level Recommendations (Roadmap)

Tracked in PineDoctor under `kernel_driver_roadmap` (`Kernel`, non-penalizing advisory):

1. **Refine [`patches/dwc3_core.patch`](../patches/dwc3_core.patch) (`drivers/usb/dwc3/core.c`)**:
   - Replace unconditional return-code ignoring with a clean `!dwc->connected` check or explicit `dwc3_gadget_pullup(false)` / EP0 teardown retry so active USB transfers never race `dwc3_core_exit()` during S3 suspend.
   - Disable unused USB Ethernet gadget (`g1` / `usb_f_ecm`) on battery (`udc/fe800000.usb` currently stays bound in `not attached` state even when USB tethering is off).
2. **Refine [`patches/rk818_battery.patch`](../patches/rk818_battery.patch) (`drivers/power/supply/rk818_battery.c`)**:
   - Restore `rk818_bat_relax_vol_calib(di)` gated on long rest (`>= 1800s` & resting current `< 50 mA`, clamped step) so coulomb drift does not accumulate overnight.
   - Report `POWER_SUPPLY_STATUS_FULL` on `CHARGE_FINISH` / termination current (`<= 100 mA`) instead of `rsoc == 100` during CV taper.
3. **Enable `CONFIG_TCP_CONG_BBR` (`tcp_bbr`) & `CONFIG_IOSCHED_KYBER` in Next Kernel Build**:
   - Currently `tcp_available_congestion_control` only offers `reno cubic`. Adding `tcp_bbr` pairs cleanly with `fq_codel` to cut tail latency and improve throughput over fluctuating 4G LTE links (PineDoctor's `kernel_wifi_tcp` check automatically offers one-tap activation if `bbr` becomes available).
4. **Root Filesystem `noatime` in `/etc/fstab`**:
   - `/media/sd` already mounts `noatime`, while `/dev/mmcblk2p2` on `/` still mounts `rw,relatime`. Switching `/` to `noatime` eliminates extra ext4 inode timestamp writes on frequent reads.
5. **Audit Optional Kernel Modules & Console Blanking**:
   - Idle modules like `joydev` (and `usb_f_ecm` / `bnep` when unused) can be unloaded/disabled if not required, and `consoleblank=300` can replace `consoleblank=0` if VT console mode is ever left active.

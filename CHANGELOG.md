# Changelog

## 2026-11-29

### PineCamera (`pinecamera/`)
- **Full 13MP (`4208×3120`) & `2104×1560` Still Capture**: Added full Sony IMX258 `4208×3120` capture mode (probing native `libcamerasrc` with multi-frame super-resolution 4-frame `2104×1560` fallback) and `2104×1560` native capture while keeping the live viewfinder smooth at `1280×720`.
- **Rear Auto Landscape Orientation Fix**: Added explicit `sensor_rotation == 270` mapping in `CameraInfo.flip_method()` (`hardware.py`) so rear `imx258` rotates properly in Auto Landscape (`left-up -> clockwise`, `right-up -> counterclockwise`, portrait `normal -> none`), leaving front `ov8858` (`sensor_rotation == 90`) unchanged.
- **White Balance & Exposure Controls**: Added Pro drawer controls for **White Balance** (`Auto`, `Daylight (5500K)`, `Cloudy (6500K)`, `Shade (7500K)`, `Tungsten (3200K)`, `Fluorescent (4000K)`), **Exposure Mode** (`Auto` with `-2.0..+2.0 EV` slider and soft-knee highlight compression + front EV bias, plus `Manual` rear Shutter `1/1000s..1/8s` and ISO `100..1600` via PipeWire `Props`).
- **Autofocus Reliability & Close-Up Modes (`Macro`, `Documents`)**: Fixed contrast AF settling on blurred frames by waiting for VCM mechanical settling (`130 ms`) + rendered viewfinder frames (`_frame_seq >= seq0 + 2`), using Gaussian-smoothed brightness-normalized Tenengrad + Laplacian sharpness scoring, a 3-stage coarse/fine/micro sweep, and low-side anti-hysteresis approach. Added `Close-up` presets (`Auto`, `Macro (Close-Up)`, `Documents` with text edge enhancement).
- **ColorChecker Color Calibration & High-Res AWB Warmup**: Added `color_calib.py` with row-normalized 3×3 linear-RGB Color Correction Matrices calibrated for both the **rear `imx258`** (`IMX258_CCM`) and **front `ov8858`** (`OV8858_CCM`, reducing chromaticity $\Delta E$ from `18.11 -> 13.40` on `2048×1536` and `22.12 -> 14.67` on `1280×720`) from live 24-patch ColorChecker captures against the chart's reference RGB table via 4-thread L2-cached OpenCV `cv2.LUT` / `cv2.transform`, enabled `Color Calib` on both sensors, and raised `pipewiresrc` high-res still warmup from `2` to `10` frames to eliminate green casts on `1600×1200`/`1920×1080`/`2048×1536` photos.
- **Native `2104×1560` Black-Frame Fix, Zero-UV Green Dash Repair & ~3× Faster 13MP Capture**: Replaced fixed warmup in `_capture_libcamera_nv12_frames()` with an adaptive AGC convergence gate (`min_warmup=5`, `y_mean >= 24.0`, `|Δy| < 3.5`), repaired RKISP1 DMA zero-UV green line bursts in `_unpack_nv12_file()` via vertical chroma interpolation, skipped the dead native `4208×3120` probe (`_native_4208_blocked = True`), switched `4208×3120` to a 2-frame burst with 4×-downscaled `phaseCorrelate`, and ran flip/crop/color calibration/unsharp at `2104×1560` prior to `cv2.INTER_CUBIC` 2× upscale (**`2.53s`** for `2104×1560`, **`3.21s`** for `4208×3120` end-to-end).

### SHARDLINE (`shardline/`)
- **Unit & Gameplay Refactor**: Renamed `"dwarf"` → `"automaton"`.
- **Spaceship Base Building & Inventory**: Added customizable spaceship hulls, accommodation units, weapon/utility hardpoints, and inventory management for equipment, resources, and creatures.
- **Visuals, Animations & Procedural Audio**: Upgraded UI graphics, menu animations, and added procedurally generated sound effects and music (`src/audio.rs`).
- **PinePhone Pro Single-Screen Bounds**: Adjusted galaxy map, planet map, ship preview, and battle layouts to fit strictly within the PinePhone Pro Wayland viewport (`360×680`, downward scrolling only where needed).

### Phosh Screenshot Quick Setting (`phosh-screenshot-qs/`)
- **Swipe-Down Screenshot Tile**: Built a native userspace Phosh Quick Setting plugin (`libphosh-plugin-screenshot-quick-setting.so` in `~/.local/lib/phosh/plugins/`), configured via systemd user drop-in (`GIO_EXTRA_MODULES`) and `gsettings`. Tapping folds the swipe-down drawer cleanly before capturing the full screen to `~/Pictures/Screenshots/` via `org.gnome.Shell.Screenshot` with desktop notifications.

### Game Concept Proposal: Dennou Grid (`docs/DENNOU_GRID_PROPOSAL.md`)
- Added the full game design concept and client/server architecture proposal for **Dennou Grid** (renamed from working title *VEILGRID*), detailing privacy-first RAM-only semantic vision extraction (`onnxruntime` + OpenCV), 4-tier geo-visualization (`tiny-world-map`, low-poly faceted terrain, OpenGeoWorld local geometry, and `tiny-world` isometric districts), and the central persistent cyberspace server.

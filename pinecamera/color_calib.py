"""Color calibration (ColorChecker-derived IMX258 CCM) and white balance / exposure processing."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
from typing import Any, Optional

import numpy as np

_cv2_mod: Any = None
_cv2_lock = threading.Lock()


def get_cv2() -> Any:
    """Lazily import OpenCV (~1s on ARM64) so PineCamera reaches live preview without blocking."""
    global _cv2_mod
    if _cv2_mod is None:
        with _cv2_lock:
            if _cv2_mod is None:
                import cv2 as _mod

                _cv2_mod = _mod
    return _cv2_mod

# Row-normalized 3x3 linear-RGB Color Correction Matrix jointly fitted from
# IMG_20261129_123544.jpg + IMG_20261129_115529.jpg against the printed 24-patch
# ColorChecker RGB table (Ridge lam=0.08; lowers CIE76 chromaticity dE:
# 17.37 raw / 16.11 prev -> 12.50 on 123544, and 19.31 raw / 15.00 prev -> 14.24 on 115529).
IMX258_CCM = np.array(
    [
        [1.0754, -0.1553, 0.0799],
        [-0.1147, 1.3544, -0.2397],
        [0.0393, -0.1991, 1.1598],
    ],
    dtype=np.float32,
)

# Row-normalized 3x3 linear-RGB Color Correction Matrix for front OV8858 sensor
# jointly fitted from IMG_20261129_131021.jpg (2048x1536) + IMG_20261129_130953.jpg (1280x720)
# against the printed 24-patch ColorChecker RGB chart (Ridge lam=0.20; lowers CIE76
# chromaticity dE from 18.11 -> 13.40 on 131021 and 22.12 -> 14.67 on 130953).
OV8858_CCM = np.array(
    [
        [1.1013, -0.0231, -0.0782],
        [-0.1555, 1.4131, -0.2575],
        [0.0542, -0.3899, 1.3357],
    ],
    dtype=np.float32,
)

# Keep Auto-WB neutral (no static tint offset) so RKISP1 AWB grays stay strictly neutral.
IMX258_AUTO_WB_TRIM = np.array([1.00, 1.00, 1.00], dtype=np.float32)

# Ordered White Balance presets: (key, ui_label, linear_rgb_gains, preview_hue_offset)
WB_PRESET_CHOICES: list[tuple[str, str, tuple[float, float, float], float]] = [
    ("auto", "Auto", (1.00, 1.00, 1.00), 0.0),
    ("daylight", "Daylight (5500K)", (1.04, 1.00, 0.96), 0.015),
    ("cloudy", "Cloudy (6500K)", (1.12, 1.00, 0.88), 0.035),
    ("shade", "Shade (7500K)", (1.20, 1.00, 0.82), 0.055),
    ("tungsten", "Tungsten (3200K)", (0.82, 1.00, 1.24), -0.065),
    ("fluorescent", "Fluorescent (4000K)", (0.94, 0.90, 1.12), -0.030),
]

WB_PRESETS: dict[str, tuple[str, tuple[float, float, float], float]] = {
    key: (label, gains, hue) for key, label, gains, hue in WB_PRESET_CHOICES
}

# Precomputed sRGB <-> linear LUTs for fast NEON OpenCV execution on 13MP (4208x3120) images
_U8_NORM = np.arange(256, dtype=np.float32) / 255.0
_SRGB_TO_LIN_LUT: np.ndarray = np.where(
    _U8_NORM <= 0.04045,
    _U8_NORM / 12.92,
    ((_U8_NORM + 0.055) / 1.055) ** 2.4,
).astype(np.float32)

_LIN_GRID = np.linspace(0.0, 1.0, 4096, dtype=np.float32)
_LIN_TO_SRGB_F = np.where(
    _LIN_GRID <= 0.0031308,
    12.92 * _LIN_GRID,
    1.055 * np.power(_LIN_GRID, 1.0 / 2.4) - 0.055,
)
_LIN_TO_SRGB_LUT: np.ndarray = np.clip(_LIN_TO_SRGB_F * 255.0 + 0.5, 0, 255).astype(np.uint8)
_STRIP_HEIGHT = 260


def get_wb_gains(wb_mode: str) -> tuple[float, float, float]:
    """Return linear RGB white balance gains for a preset key."""
    preset = WB_PRESETS.get(wb_mode)
    return preset[1] if preset is not None else (1.0, 1.0, 1.0)


def get_wb_preview_hue(wb_mode: str) -> float:
    """Return subtle videobalance hue offset approximating WB preset on live preview."""
    preset = WB_PRESETS.get(wb_mode)
    return preset[2] if preset is not None else 0.0


def get_wb_label(wb_mode: str) -> str:
    """Return human-readable label for a white balance preset."""
    preset = WB_PRESETS.get(wb_mode)
    return preset[0] if preset is not None else "Auto"


def select_sensor_ccm(
    sensor: Optional[str] = None,
    is_rear_imx258: Optional[bool] = None,
) -> Optional[np.ndarray]:
    """Select the calibrated 3x3 CCM for PinePhone Pro sensors (IMX258 / OV8858) only."""
    if sensor:
        s = sensor.lower()
        if "ov8858" in s or s == "front":
            return OV8858_CCM
        if "imx258" in s or s == "rear":
            return IMX258_CCM
        # Any other explicitly named sensor (e.g. OnePlus 6 imx519/imx376/imx371) uses native libcamera colors
        return None
    if is_rear_imx258 is True:
        return IMX258_CCM
    if is_rear_imx258 is False:
        return OV8858_CCM
    return None


def _process_strip(
    rgb_in: np.ndarray,
    rgb_out: np.ndarray,
    y0: int,
    y1: int,
    gains: np.ndarray,
    mat_eff: np.ndarray,
    apply_soft_knee: bool,
    ccm: Optional[np.ndarray],
) -> None:
    """Transform a horizontal strip via NEON OpenCV LUT + 3x3 CCM in L2-friendly memory."""
    cv2 = get_cv2()
    chunk = cv2.LUT(rgb_in[y0:y1], _SRGB_TO_LIN_LUT)
    if apply_soft_knee:
        chunk *= gains
        hi = chunk > 0.85
        if np.any(hi):
            chunk[hi] = 0.85 + 0.15 * np.tanh((chunk[hi] - 0.85) / 0.15)
        if ccm is not None:
            cv2.transform(chunk, ccm, dst=chunk)
    else:
        # Combined linear WB * EV * CCM matrix applied in one NEON pass
        cv2.transform(chunk, mat_eff, dst=chunk)

    np.clip(chunk, 0.0, 1.0, out=chunk)
    chunk *= np.float32(4095.0)
    rgb_out[y0:y1] = _LIN_TO_SRGB_LUT[chunk.astype(np.int32)]


def apply_color_pipeline(
    rgb: np.ndarray,
    *,
    wb_mode: str = "auto",
    exposure_ev: float = 0.0,
    color_calib: bool = True,
    is_rear_imx258: Optional[bool] = True,
    sensor: Optional[str] = None,
    document_mode: bool = False,
    max_workers: Optional[int] = None,
) -> np.ndarray:
    """Apply linear WB, EV gain with soft-knee highlight compression, sensor CCM, and optional document crispness."""
    ccm = select_sensor_ccm(sensor=sensor, is_rear_imx258=is_rear_imx258) if color_calib else None
    apply_ccm = ccm is not None
    has_wb = wb_mode != "auto" or apply_ccm
    has_ev = abs(float(exposure_ev)) > 1e-3

    if not apply_ccm and not has_wb and not has_ev and not document_mode:
        return np.ascontiguousarray(rgb)

    out = np.ascontiguousarray(rgb)
    cv2 = get_cv2()
    workers = 2 if max_workers is None else max(1, int(max_workers))
    prev_cv_threads = cv2.getNumThreads()
    try:
        # Prevent nested OpenCV thread-pool contention alongside Python worker threads on battery.
        cv2.setNumThreads(1)
        if apply_ccm or has_wb or has_ev:
            gains = np.array(get_wb_gains(wb_mode), dtype=np.float32)
            if wb_mode == "auto" and ccm is IMX258_CCM:
                gains = gains * IMX258_AUTO_WB_TRIM
            if has_ev:
                gains = gains * np.float32(2.0 ** (float(exposure_ev) * 0.5))

            base_ccm = ccm if ccm is not None else np.eye(3, dtype=np.float32)
            mat_eff = (base_ccm * gains[np.newaxis, :]).astype(np.float32)
            apply_soft_knee = bool(has_ev and float(exposure_ev) > 0.0)

            h = out.shape[0]
            dst = np.empty_like(out)
            if workers > 1 and h * out.shape[1] >= 1_000_000:
                ranges = [(y, min(h, y + _STRIP_HEIGHT)) for y in range(0, h, _STRIP_HEIGHT)]
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(
                        pool.map(
                            lambda r: _process_strip(
                                out, dst, r[0], r[1], gains, mat_eff, apply_soft_knee, ccm
                            ),
                            ranges,
                        )
                    )
            else:
                for y in range(0, h, _STRIP_HEIGHT):
                    _process_strip(
                        out, dst, y, min(h, y + _STRIP_HEIGHT), gains, mat_eff, apply_soft_knee, ccm
                    )
            out = dst

        if document_mode:
            # Crisp edge enhancement for photographed text & documents
            blur = cv2.GaussianBlur(out, (0, 0), 1.2)
            out = cv2.addWeighted(out, 1.35, blur, -0.35, 0)
    finally:
        cv2.setNumThreads(prev_cv_threads)

    return np.ascontiguousarray(out)

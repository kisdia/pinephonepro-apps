"""QR / barcode scanning powered by libzbar.so.0 via ctypes with OpenCV fallback."""

from __future__ import annotations

import ctypes
import re
import threading
import urllib.parse
from typing import Optional

import numpy as np

from .color_calib import get_cv2

ZBAR_LIB_PATH = "/usr/lib/aarch64-linux-gnu/libzbar.so.0"
# FourCC 'Y800' in little-endian uint32
Y800_FOURCC = int.from_bytes(b"Y800", "little")
ZBAR_CFG_ENABLE = 0
ZBAR_NONE = 0
ZBAR_DATABAR = 34
ZBAR_DATABAR_EXP = 35

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_WWW_URL_RE = re.compile(r"^www\.[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?$", re.IGNORECASE)


def extract_web_url(text: str) -> Optional[str]:
    """Return a normalized http/https web link from a QR payload, or None."""
    clean = (text or "").strip()
    if not clean:
        return None

    candidate: Optional[str] = None
    lower = clean.lower()
    if lower.startswith(("http://", "https://")) and " " not in clean:
        candidate = clean
    elif _WWW_URL_RE.match(clean):
        candidate = "https://" + clean
    else:
        match = _URL_IN_TEXT_RE.search(clean)
        if match:
            candidate = match.group(0)

    if not candidate:
        return None

    candidate = candidate.rstrip(".,);]>\"'")
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.scheme != parsed.scheme.lower():
        parsed = parsed._replace(scheme=parsed.scheme.lower())
    return urllib.parse.urlunsplit(parsed)


class QRScanner:
    """Lightweight ZBar QR and barcode decoder using libzbar.so.0 with OpenCV fallback."""

    def __init__(self, lib_path: str = ZBAR_LIB_PATH) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self.available = False
        self._lib: Optional[ctypes.CDLL] = None
        self._scanner = None
        self._cv_detector = None
        self._cv_checked = False
        try:
            lib = ctypes.CDLL(lib_path)
            self._configure_ctypes(lib)
            scanner = lib.zbar_image_scanner_create()
            if scanner:
                lib.zbar_image_scanner_set_config(scanner, 0, ZBAR_CFG_ENABLE, 1)
                # Disable buggy ZBar DataBar decoders that assert in decoder/databar.c on camera noise
                lib.zbar_image_scanner_set_config(scanner, ZBAR_DATABAR, ZBAR_CFG_ENABLE, 0)
                lib.zbar_image_scanner_set_config(scanner, ZBAR_DATABAR_EXP, ZBAR_CFG_ENABLE, 0)
                self._lib = lib
                self._scanner = scanner
                self.available = True
        except OSError:
            self.available = self._get_cv_detector() is not None

    def _get_cv_detector(self):
        if not self._cv_checked:
            self._cv_checked = True
            try:
                cv2 = get_cv2()
                self._cv_detector = cv2.QRCodeDetector() if cv2 is not None else None
            except Exception:
                self._cv_detector = None
        return self._cv_detector

    @staticmethod
    def _configure_ctypes(lib: ctypes.CDLL) -> None:
        lib.zbar_image_scanner_create.restype = ctypes.c_void_p
        lib.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]
        lib.zbar_image_scanner_set_config.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.zbar_image_scanner_set_config.restype = ctypes.c_int

        lib.zbar_image_create.restype = ctypes.c_void_p
        lib.zbar_image_destroy.argtypes = [ctypes.c_void_p]
        lib.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.zbar_image_set_size.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        lib.zbar_image_set_data.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        lib.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.zbar_scan_image.restype = ctypes.c_int

        lib.zbar_image_first_symbol.argtypes = [ctypes.c_void_p]
        lib.zbar_image_first_symbol.restype = ctypes.c_void_p
        lib.zbar_symbol_next.argtypes = [ctypes.c_void_p]
        lib.zbar_symbol_next.restype = ctypes.c_void_p
        lib.zbar_symbol_get_type.argtypes = [ctypes.c_void_p]
        lib.zbar_symbol_get_type.restype = ctypes.c_int
        lib.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
        lib.zbar_symbol_get_data.restype = ctypes.c_char_p
        lib.zbar_get_symbol_name.argtypes = [ctypes.c_int]
        lib.zbar_get_symbol_name.restype = ctypes.c_char_p

    def _scan_gray_zbar(self, gray: np.ndarray) -> list[tuple[str, str]]:
        scan_h, scan_w = gray.shape[0], gray.shape[1]
        gray_bytes = np.ascontiguousarray(gray).tobytes()
        buf_c = ctypes.create_string_buffer(gray_bytes, len(gray_bytes))

        with self._lock:
            if self._closed or not self._lib or not self._scanner:
                return []
            img = self._lib.zbar_image_create()
            if not img:
                return []

            results: list[tuple[str, str]] = []
            try:
                self._lib.zbar_image_set_format(img, Y800_FOURCC)
                self._lib.zbar_image_set_size(img, scan_w, scan_h)
                self._lib.zbar_image_set_data(img, buf_c, len(gray_bytes), None)
                n = self._lib.zbar_scan_image(self._scanner, img)
                if n > 0:
                    sym = self._lib.zbar_image_first_symbol(img)
                    while sym:
                        raw_data = self._lib.zbar_symbol_get_data(sym)
                        sym_type = self._lib.zbar_symbol_get_type(sym)
                        type_name_b = self._lib.zbar_get_symbol_name(sym_type)
                        type_name = type_name_b.decode("utf-8", errors="replace") if type_name_b else "QR"
                        if raw_data:
                            text = raw_data.decode("utf-8", errors="replace").strip()
                            if text:
                                results.append((type_name, text))
                        sym = self._lib.zbar_symbol_next(sym)
            finally:
                self._lib.zbar_image_destroy(img)
            return results

    def scan_rgb_frame(
        self,
        rgb_bytes: bytes,
        width: int,
        height: int,
        *,
        aggressive: bool = True,
    ) -> list[tuple[str, str]]:
        """Scan an RGB24 frame buffer and return decoded (symbol_type, text) pairs."""
        if not self.available or self._closed:
            return []
        expected = width * height * 3
        if len(rgb_bytes) < expected:
            return []

        arr = np.frombuffer(rgb_bytes, dtype=np.uint8, count=expected).reshape((height, width, 3))
        if not aggressive and width >= 640 and height >= 480:
            arr = arr[::2, ::2]

        # Fast integer luminance conversion
        gray = (
            (arr[:, :, 0].astype(np.uint16) * 77
             + arr[:, :, 1].astype(np.uint16) * 150
             + arr[:, :, 2].astype(np.uint16) * 29) >> 8
        ).astype(np.uint8)

        results = self._scan_gray_zbar(gray)
        if not aggressive or results or self._closed:
            return results
        detector = self._get_cv_detector()
        if detector is None:
            return results
        cv2 = get_cv2()

        try:
            data, _pts, _ = detector.detectAndDecode(gray)
            if data and data.strip():
                return [("QR-Code", data.strip())]
            # Contrast-enhanced binary retry for dim or slightly angled QR codes
            _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
            results = self._scan_gray_zbar(thresh)
            if results:
                return results
            data2, _pts2, _ = detector.detectAndDecode(thresh)
            if data2 and data2.strip():
                return [("QR-Code", data2.strip())]
        except Exception:
            pass
        return []

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.available = False
            if self._lib and self._scanner:
                self._lib.zbar_image_scanner_destroy(self._scanner)
                self._scanner = None

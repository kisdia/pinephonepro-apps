"""QR / barcode scanning powered by libzbar.so.0 via ctypes."""

from __future__ import annotations

import ctypes
from typing import Optional

import numpy as np

ZBAR_LIB_PATH = "/usr/lib/aarch64-linux-gnu/libzbar.so.0"
# FourCC 'Y800' in little-endian uint32
Y800_FOURCC = int.from_bytes(b"Y800", "little")
ZBAR_CFG_ENABLE = 0
ZBAR_NONE = 0


class QRScanner:
    """Lightweight ZBar QR and barcode decoder using libzbar.so.0."""

    def __init__(self, lib_path: str = ZBAR_LIB_PATH) -> None:
        self.available = False
        self._lib: Optional[ctypes.CDLL] = None
        self._scanner = None
        try:
            lib = ctypes.CDLL(lib_path)
            self._configure_ctypes(lib)
            scanner = lib.zbar_image_scanner_create()
            if scanner:
                # Enable all symbologies (or specifically QR + common barcodes)
                lib.zbar_image_scanner_set_config(scanner, 0, ZBAR_CFG_ENABLE, 1)
                self._lib = lib
                self._scanner = scanner
                self.available = True
        except OSError:
            self.available = False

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

    def scan_rgb_frame(self, rgb_bytes: bytes, width: int, height: int) -> list[tuple[str, str]]:
        """Scan an RGB24 frame buffer and return decoded (symbol_type, text) pairs."""
        if not self.available or not self._lib or not self._scanner:
            return []
        expected = width * height * 3
        if len(rgb_bytes) < expected:
            return []

        arr = np.frombuffer(rgb_bytes, dtype=np.uint8, count=expected).reshape((height, width, 3))
        if width > 640:
            arr = arr[::2, ::2, :]
            scan_h, scan_w = arr.shape[0], arr.shape[1]
        else:
            scan_h, scan_w = height, width
        # Fast integer luminance conversion to contiguous Y800 buffer
        gray = (
            (arr[:, :, 0].astype(np.uint16) * 77
             + arr[:, :, 1].astype(np.uint16) * 150
             + arr[:, :, 2].astype(np.uint16) * 29) >> 8
        ).astype(np.uint8)
        gray_bytes = np.ascontiguousarray(gray).tobytes()
        buf_c = ctypes.create_string_buffer(gray_bytes, len(gray_bytes))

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

    def close(self) -> None:
        if self._lib and self._scanner:
            self._lib.zbar_image_scanner_destroy(self._scanner)
            self._scanner = None

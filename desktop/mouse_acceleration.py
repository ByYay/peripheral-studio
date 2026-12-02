"""Current user's Windows pointer acceleration (Enhance pointer precision)."""
import ctypes
from ctypes import wintypes
from threading import Lock


class MouseAcceleration:
    def __init__(self):
        self._lock = Lock()
        self._spi = ctypes.WinDLL("user32", use_last_error=True).SystemParametersInfoW
        self._spi.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        self._spi.restype = wintypes.BOOL

    def _read(self):
        values = (ctypes.c_int * 3)()
        if not self._spi(0x0003, 0, values, 0):  # SPI_GETMOUSE
            raise ctypes.WinError(ctypes.get_last_error())
        return values

    def enabled(self):
        with self._lock:
            return bool(self._read()[2])

    def set(self, enabled):
        with self._lock:
            values = self._read()
            if bool(values[2]) != enabled:
                values[2] = int(enabled)  # Keep the existing two acceleration thresholds.
                if not self._spi(0x0004, 0, values, 3):  # SPI_SETMOUSE, persist and notify
                    raise ctypes.WinError(ctypes.get_last_error())
            actual = bool(self._read()[2])
            if actual != enabled:
                raise OSError("Windows did not retain the requested mouse acceleration.")
            return actual

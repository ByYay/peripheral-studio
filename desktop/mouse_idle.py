"""Turn off the Aerox LEDs after physical mouse inactivity while the app runs."""
import ctypes as c
from ctypes import wintypes as w
import logging
import re
import threading
import time

from hardware import AEROX_PRODUCTS

LOGGER = logging.getLogger(__name__)
IDLE_SECONDS = 30 * 60
WM_INPUT, WM_INPUT_DEVICE_CHANGE = 0x00ff, 0x00fe
RIDEV_REMOVE, RIDEV_INPUTSINK, RIDEV_DEVNOTIFY = 1, 0x100, 0x2000
RID_INPUT, RIDI_DEVICENAME = 0x10000003, 0x20000007
UINT_ERROR = 0xffffffff
PRODUCT = re.compile(r"\bvid_1038&pid_([0-9a-f]{4})\b", re.IGNORECASE)


class IdleLight:
    """Input callbacks record activity only. All device I/O runs in the worker."""

    def __init__(self, set_dark, timeout=IDLE_SECONDS, clock=time.monotonic):
        self.set_dark, self.timeout, self.clock = set_dark, timeout, clock
        self.last_activity = clock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._awaiting_activity = False
        self._thread = threading.Thread(target=self._run, name="mouse-light-idle", daemon=True)

    def set_timeout(self, seconds):
        self.timeout = seconds
        self._wake.set()

    def start(self):
        self._thread.start()

    def activity(self):
        self.last_activity = self.clock()
        if self._awaiting_activity:
            self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        self._thread.join()

    def _run(self):
        applied = False
        try:
            while not self._stop.is_set():
                self._wake.clear()
                remaining = self.timeout - (self.clock() - self.last_activity)
                dark = remaining <= 0
                self._awaiting_activity = dark
                if applied is not dark:
                    try:
                        self.set_dark(dark)
                    except (OSError, RuntimeError, ValueError) as exc:
                        applied = None
                        LOGGER.debug("Waiting for mouse lighting: %s", exc)
                        if not self._stop.is_set():
                            self._wake.wait(15)
                    else:
                        applied = dark
                    continue
                if not self._stop.is_set():
                    self._wake.wait(None if dark else min(remaining, threading.TIMEOUT_MAX))
        finally:
            if applied is not False:
                try:
                    self.set_dark(False)
                except (OSError, RuntimeError, ValueError) as exc:
                    LOGGER.debug("Could not restore the mouse light: %s", exc)


class RawInputDevice(c.Structure):
    _fields_ = [("usage_page", w.USHORT), ("usage", w.USHORT), ("flags", w.DWORD), ("window", w.HWND)]


class RawHeader(c.Structure):
    _fields_ = [("type", w.DWORD), ("size", w.DWORD), ("device", w.HANDLE), ("parameter", w.WPARAM)]


class RawMouse(c.Structure):
    _fields_ = [("flags", w.USHORT), ("buttons", w.ULONG), ("raw_buttons", w.ULONG),
                ("x", w.LONG), ("y", w.LONG), ("extra", w.ULONG)]


class MousePacket(c.Structure):
    _fields_ = [("header", RawHeader), ("mouse", RawMouse)]


class RawMouseActivity:
    """Use the tray window for background mouse input; identify the wired or wireless Aerox."""

    def __init__(self, hwnd, activity):
        self.hwnd, self.activity = hwnd, activity
        self.devices = {}
        self._packet = MousePacket()
        self._size = w.UINT()
        self._user = c.WinDLL("user32", use_last_error=True)
        self._user.RegisterRawInputDevices.argtypes = (c.POINTER(RawInputDevice), w.UINT, w.UINT)
        self._user.RegisterRawInputDevices.restype = w.BOOL
        self._user.GetRawInputData.argtypes = (w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT), w.UINT)
        self._user.GetRawInputData.restype = w.UINT
        self._user.GetRawInputDeviceInfoW.argtypes = (w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT))
        self._user.GetRawInputDeviceInfoW.restype = w.UINT

    def register(self, enabled):
        flags, hwnd = (RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, self.hwnd) if enabled else (RIDEV_REMOVE, None)
        device = RawInputDevice(1, 2, flags, hwnd)
        if not self._user.RegisterRawInputDevices(c.byref(device), 1, c.sizeof(device)):
            raise c.WinError(c.get_last_error())

    def input(self, handle):
        self._size.value = c.sizeof(self._packet)
        read = self._user.GetRawInputData(handle, RID_INPUT, c.byref(self._packet), c.byref(self._size), c.sizeof(RawHeader))
        header, mouse = self._packet.header, self._packet.mouse
        if read == c.sizeof(self._packet) and header.type == 0 and header.device and (mouse.x or mouse.y or mouse.buttons & 0xffff):
            device = header.device
            if device not in self.devices:
                self.devices[device] = self._is_aerox(device)
            if self.devices[device]:
                self.activity()

    def _is_aerox(self, device):
        length = w.UINT()
        query = self._user.GetRawInputDeviceInfoW
        if query(device, RIDI_DEVICENAME, None, c.byref(length)) != 0 or not length.value:
            return False
        name = c.create_unicode_buffer(length.value)
        if query(device, RIDI_DEVICENAME, name, c.byref(length)) == UINT_ERROR:
            return False
        match = PRODUCT.search(name.value)
        return match is not None and int(match[1], 16) in AEROX_PRODUCTS

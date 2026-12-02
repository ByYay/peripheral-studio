"""Expose a failed Shell_NotifyIcon registration so startup can retry it."""
import ctypes
import logging
from threading import Lock

from pystray._win32 import Icon, win32

from .mouse_idle import IdleLight, RawMouseActivity, WM_INPUT, WM_INPUT_DEVICE_CHANGE


LOGGER = logging.getLogger(__name__)


class WindowsTrayIcon(Icon):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._idle_lock = Lock()
        self._idle_requested = None
        self._idle_closed = False
        self._mouse_activity = None
        self._idle_light = None
        self._message_handlers[WM_INPUT] = self._on_raw_input
        self._message_handlers[WM_INPUT_DEVICE_CHANGE] = self._on_raw_device_change

    def set_mouse_idle(self, set_dark, minutes=30):
        with self._idle_lock:
            if self._idle_closed:
                raise OSError('The tray is closing')
            previous = self._idle_requested, getattr(self, "_idle_minutes", 30)
            self._idle_minutes = minutes
            if self._idle_light and set_dark:
                self._idle_light.set_timeout(minutes * 60)
            self._idle_requested = set_dark
            try:
                self._configure_mouse_idle()
            except OSError:
                self._idle_requested, self._idle_minutes = previous
                raise

    def initialize_mouse_idle(self):
        with self._idle_lock:
            self._configure_mouse_idle()

    def stop(self):
        with self._idle_lock:
            self._idle_closed = True
            self._idle_requested = None
            try:
                self._configure_mouse_idle()
            except OSError as exc:
                LOGGER.warning("Could not unregister mouse activity: %s", exc)
        super().stop()

    def _configure_mouse_idle(self):
        if self._idle_requested is not None and self._hwnd and self._mouse_activity is None:
            light = IdleLight(self._idle_requested, timeout=self._idle_minutes * 60)
            activity = RawMouseActivity(self._hwnd, light.activity)
            activity.register(True)
            self._mouse_activity, self._idle_light = activity, light
            light.start()
        elif self._idle_requested is None and self._mouse_activity is not None:
            activity, light = self._mouse_activity, self._idle_light
            try:
                activity.register(False)
            except OSError:
                if self._idle_closed:
                    light.close()
                raise
            light.close()
            self._mouse_activity = self._idle_light = None

    def _on_raw_input(self, wparam, lparam):
        try:
            activity = self._mouse_activity
            if activity is not None:
                activity.input(lparam)
        finally:
            win32.DefWindowProc(self._hwnd, WM_INPUT, wparam, lparam)

    def _on_raw_device_change(self, _wparam, lparam):
        activity = self._mouse_activity
        if activity is not None:
            activity.devices.pop(ctypes.c_void_p(lparam).value, None)

    def _assert_icon_handle(self):
        if not self._icon_handle:
            self._icon_handle = win32.LoadImage(None, str(self.icon), win32.IMAGE_ICON, 0, 0,
                                                win32.LR_DEFAULTSIZE | win32.LR_LOADFROMFILE)
            if not self._icon_handle:
                raise ctypes.WinError()

    def _message(self, code, flags, **kwargs):
        if code != win32.NIM_ADD:
            return super()._message(code, flags, **kwargs)
        data = win32.NOTIFYICONDATAW(cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW),
                                     hWnd=self._hwnd, uID=0, uFlags=flags, **kwargs)
        if not win32.Shell_NotifyIcon(code, data):
            raise OSError("Explorer could not register the tray icon")

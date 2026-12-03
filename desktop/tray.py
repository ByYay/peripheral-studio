"""Windows tray lifetime and notifications from confirmed device telemetry."""

import logging
from pathlib import Path
from backend.battery_events import BatteryEvents, BatteryEvent
from threading import Event

from .strings import text


LOGGER = logging.getLogger(__name__)
ICON = Path(__file__).parent / "assets" / "upm.ico"  # drawn by packaging/make_icon.py


class TrayController:
    def __init__(self, lifecycle, read_devices, *, hardware=True, read_language=lambda: "en", autostart=None):
        # Deferred imports keep policy unit tests independent of native GUI libraries.
        import pystray
        from .tray_icon import WindowsTrayIcon

        self.lifecycle = lifecycle  # desktop.lifecycle.WindowLifecycle
        self.autostart = autostart  # desktop.autostart.Autostart
        self.read_devices = read_devices
        self.hardware = hardware
        self.read_language = read_language
        self.keyboard_alerts = BatteryEvents(grace_seconds=15)
        self.alerts = BatteryEvents(grace_seconds=15)
        self._battery_indicators = True
        self.stopped = Event()
        self._check = Event()  # a device came back: check batteries now
        self.ready = Event()
        self.icon = WindowsTrayIcon(
            "UnifiedPeripheralManager", ICON, "Unified Peripheral Manager",
            # Callable texts are re-read whenever the native menu is rebuilt.
            menu=pystray.Menu(
                pystray.MenuItem(lambda _: self._text("tray.show"), self.show, default=True),
                pystray.MenuItem(lambda _: self._text("tray.hide"), self.hide),
                pystray.MenuItem(lambda _: self._text("tray.startup"), self.toggle_startup,
                                 checked=lambda _: self.starts_with_windows(),
                                 visible=autostart is not None and autostart.available),
                pystray.MenuItem(lambda _: self._text("tray.quit"), self.quit),
            ),
        )

    def _text(self, key, **values):
        return text(self.read_language(), key, **values)

    def refresh_language(self, *_):
        self.icon.update_menu()

    def show(self, *_):
        self.lifecycle.show()

    def hide(self, *_):
        self.lifecycle.hide()

    def starts_with_windows(self):
        try:
            return self.autostart.enabled()
        except OSError:
            return False

    def toggle_startup(self, *_):
        try:
            self.autostart.set(not self.starts_with_windows())
        except OSError as exc:
            LOGGER.warning("Could not change the Windows startup entry (%s)", type(exc).__name__)
        self.icon.update_menu()

    def quit(self, *_):
        self.stopped.set()
        self.lifecycle.quit()

    def start(self):
        self.icon.run_detached(setup=self._monitor)

    def set_mouse_idle(self, set_dark, minutes=30):
        self.icon.set_mouse_idle(set_dark, minutes)

    def set_battery_indicators(self, enabled):
        self._battery_indicators = enabled
        self.check_now()

    def battery_sample(self, devices):
        # Driven by the existing presence worker independently of tray icon refresh.
        self._submit_battery(self.alerts, devices)

    def keyboard_battery_sample(self, devices):
        self._submit_battery(self.keyboard_alerts, devices)

    def _submit_battery(self, tracker, devices):
        for event in tracker.update(devices):
            if not self.stopped.is_set():
                self.icon.osd.submit(event, self.read_language())

    def test_osd(self, event):
        level = {"charging": 56, "unplugged": 64, "full": 100, "low20": 20, "low10": 10, "critical5": 5}[event]
        name = "Örnek fare" if self.read_language() == "tr" else "Test mouse"
        return self.icon.osd.submit(BatteryEvent(event, name, "mouse", level), self.read_language())

    def _monitor(self, icon):
        while not self.stopped.is_set():
            try:
                icon.visible = True
                break
            except OSError:
                # Explorer may not have created its notification area yet at sign-in.
                if self.stopped.wait(1):
                    return
        else:
            return
        try:
            icon.initialize_mouse_idle()
        except OSError as exc:
            LOGGER.warning("Could not start mouse inactivity monitoring: %s", exc)
        self.ready.set()
        failed = False
        while not self.stopped.is_set():
            self._check.clear()
            if self.stopped.is_set():
                break
            try:
                if not self._battery_indicators:
                    icon.update_batteries([])
                else:
                    icon.update_batteries(self.read_devices(), simulation=not self.hardware)
                failed = False
            except Exception as exc:
                if not failed:
                    LOGGER.warning("Tray battery refresh failed (%s)", type(exc).__name__)
                failed = True
            self._check.wait(60)

    def check_now(self):
        self._check.set()

    def stop(self):
        self.stopped.set()
        self._check.set()
        self.icon.stop()

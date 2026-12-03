import unittest
from unittest.mock import patch

from desktop.battery_icons import low_batteries
from desktop.taskbar_battery import render
from desktop.tray_icon import WindowsTrayIcon, win32


def device(key, level, connection="connected", status="connected"):
    return dict(id=key, name=key, batteryPercent=level, connection=connection, status={"code":status})


class TrayBatteryTests(unittest.TestCase):
    def test_only_real_connected_devices_strictly_below_twenty(self):
        for level in (None, -1, True, 20, 21, 100):
            self.assertFalse(low_batteries([device("g733", level)]))
        for connection,status in (("simulated","connected"),("connected","unavailable"),("disconnected","connected")):
            self.assertFalse(low_batteries([device("g733", 10, connection, status)]))
        expected = {"g733": ("g733", 0), "aerox-3": ("aerox-3", 19)}
        self.assertEqual(low_batteries([device(key, level) for key, (_,level) in expected.items()]), expected)
        self.assertEqual(len({render(((key, 19),), 96, False).tobytes() for key in ("g733","aerox-3","mx-keys-mini")}), 3)
        self.assertNotEqual(render((("g733", 1),), 96, False).tobytes(), render((("g733", 19),), 96, False).tobytes())

    def test_taskbar_strip_scales_and_shows_changed_levels(self):
        from desktop.taskbar_battery import render
        levels = (("g733", 19), ("aerox-3", 12))
        image = render(levels, 96, False)
        self.assertEqual(image.mode, "RGBA")
        alpha = image.getchannel("A")
        self.assertEqual(alpha.getextrema(), (0, 255))
        self.assertFalse(alpha.crop((0, 0, image.width, 1)).getbbox())
        self.assertTrue(any(0 < a < 255 for a in alpha.getdata()))
        self.assertEqual(image.size, (116, 26))
        self.assertEqual(render(levels, 192, True).size, (232, 52))
        self.assertNotEqual(image.tobytes(), render((("g733", 18), levels[1]), 96, False).tobytes())

    def test_demo_levels_use_only_simulated_devices_and_tooltips(self):
        from backend.providers import SimulatedProvider
        devices = [d.to_dict() for d in SimulatedProvider().devices()]
        self.assertEqual(low_batteries(devices), {})
        preview = low_batteries([*devices, device("mx-keys-mini", 9)], simulation=True)
        self.assertEqual({k: v[1] for k, v in preview.items()}, {"aerox-3": 12, "g733": 19, "mx-keys-mini": 8})
        self.assertTrue(all(name.startswith("Demo") for name, _ in preview.values()))

    def test_switch_wakes_monitor_and_preserves_hardware_alerts(self):
        from threading import Event, Thread
        from unittest.mock import Mock
        from desktop.tray import TrayController
        for hardware in (True, False):
            with self.subTest(hardware=hardware):
                source = [device("g733", 19)] if hardware else [
                    device("g733", 19, "simulated", "simulated")]
                with patch("desktop.tray_icon.WindowsTrayIcon"):
                    tray = TrayController(Mock(), lambda: source, hardware=hardware)
                icon = Mock(HAS_NOTIFICATION=True)
                refreshed = Event()
                frames = []
                def update(devices, *, simulation=False):
                    frames.append(low_batteries(devices, simulation=simulation))
                    refreshed.set()
                icon.update_batteries.side_effect = update
                tray.set_battery_indicators(False)
                worker = Thread(target=tray._monitor, args=(icon,), daemon=True)
                worker.start()
                try:
                    for index, enabled in enumerate((False, True, False)):
                        if index:
                            refreshed.clear()
                            tray.set_battery_indicators(enabled)
                        self.assertTrue(refreshed.wait(2))
                        self.assertEqual(bool(frames[-1]), enabled)
                finally:
                    tray.stopped.set()
                    tray.check_now()
                    worker.join(2)
                self.assertFalse(worker.is_alive())
                icon.notify.assert_not_called()
                icon.osd.submit.assert_not_called()  # First sample establishes the baseline.

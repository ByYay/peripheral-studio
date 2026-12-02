import ctypes as c
import threading
import unittest
from unittest.mock import Mock, patch

from desktop.mouse_idle import IdleLight, MousePacket, RawMouseActivity


class IdleLightTests(unittest.TestCase):
    def test_the_timer_resets_and_restores_on_activity(self):
        changed = threading.Event()
        transitions = []

        def set_dark(value):
            transitions.append(value)
            changed.set()

        now = [0]
        light = IdleLight(set_dark, clock=lambda: now[0])
        light.start()
        self.addCleanup(light.close)
        now[0] = 1799
        light.activity()
        now[0] = 1800
        light._wake.set()
        self.assertFalse(changed.wait(0.05))
        now[0] = 3599
        light._wake.set()
        self.assertTrue(changed.wait(2))
        self.assertEqual(transitions, [True])
        changed.clear()
        light.activity()
        self.assertTrue(changed.wait(2))
        self.assertEqual(transitions, [True, False])

    def test_changing_duration_recalculates_from_last_activity(self):
        changed = threading.Event()
        now = [0]
        light = IdleLight(lambda dark: changed.set() if dark else None, clock=lambda: now[0])
        light.start()
        self.addCleanup(light.close)
        now[0] = 61
        light.set_timeout(60)
        self.assertTrue(changed.wait(1))

    def test_only_aerox_movement_buttons_and_wheel_register(self):
        activity = Mock()
        user = Mock()
        with patch("desktop.mouse_idle.c.WinDLL", return_value=user):
            raw = RawMouseActivity(1, activity)

        packet = MousePacket()
        packet.header.device = 42

        def read(_handle, _command, buffer, *_):
            c.memmove(buffer, c.byref(packet), c.sizeof(packet))
            return c.sizeof(packet)

        user.GetRawInputData.side_effect = read
        def device_name(device, _command, buffer, length):
            name = r"\\?\HID#VID_1038&PID_1838&MI_00#test" if device == 42 else r"\\?\HID#VID_0000&PID_1000#test"
            if buffer is None:
                c.cast(length, c.POINTER(c.c_uint))[0] = len(name) + 1
                return 0
            buffer.value = name
            return len(name)
        user.GetRawInputDeviceInfoW.side_effect = device_name

        raw.input(1)
        packet.mouse.x = 1
        packet.header.device = 43
        raw.input(1)
        activity.assert_not_called()
        packet.header.device = 42
        raw.input(1)
        packet.mouse.x = 0
        for buttons in (1, 0x0400):  # click and wheel
            packet.mouse.buttons = buttons
            raw.input(1)
        self.assertEqual(activity.call_count, 3)

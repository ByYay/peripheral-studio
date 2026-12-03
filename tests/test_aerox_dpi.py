import unittest
from unittest.mock import Mock, patch

from hardware import DeviceError, PeripheralAPI
from hardware.runtime import HardwareManager


class DpiTests(unittest.TestCase):
    def test_actual_transport_and_receipts(self):
        api = PeripheralAPI(allow_unverified_writes=True)
        mouse = Mock()
        with patch.object(api, '_open', return_value=mouse):
            for reply, status in (([0x6d], 'acknowledged'), (None, 'sent')):
                mouse.set_sensitivity.return_value = reply
                receipt = api.set_setting('aerox-3', 'dpi_pair', 800)
                mouse.set_sensitivity.assert_called_with([800, 800])
                self.assertEqual(receipt['status'], status)
                self.assertFalse(receipt['readback_verified'])
            for reply in ([], [0x40, 0xff], [0xd2, 0x13]):
                mouse.set_sensitivity.return_value = reply
                with self.assertRaises(DeviceError):
                    api.set_setting('aerox-3', 'dpi_pair', 800)
            mouse.set_sensitivity.side_effect = [[0x40,0xff], [0x6d]]
            self.assertEqual(api.set_setting('aerox-3', 'dpi', 800)['status'], 'acknowledged')
            mouse.set_buttons_mapping.assert_not_called()

    def test_press_preserves_800_and_is_not_a_keyboard_shortcut(self):
        manager = HardwareManager()
        manager._writer = Mock()
        state = manager.dpi_events
        state.write(800, 'action')
        self.assertIsNone(state.observed)
        lookup = {9:800, 18:1600}
        def report(index, *levels):
            return state.consume([0xad, len(levels), index, *levels], lookup)
        self.assertFalse(report(0, 9, 9))
        self.assertTrue(report(1, 9, 9))
        self.assertFalse(report(1, 9, 9))
        self.assertTrue(report(0, 9, 9))
        self.assertEqual(state.observed[0], 800)
        self.assertFalse(report(1, 9, 18))
        self.assertEqual(state.observed[0], 1600)
        state.detach()
        self.assertIsNone(state.observed)
        self.assertFalse(report(1, 9, 9))  # no pre-reconnect edge survives
        for packet in ([], [0], [0xad,2,2,9,9], [0xad,2,0,9], [0xad,1,0,255]):
            self.assertFalse(state.consume(packet,lookup))
        manager._writer.set_setting.assert_called_once_with('aerox-3','dpi_pair',800)

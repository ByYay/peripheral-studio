import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from backend.battery_events import BatteryEvent, BatteryEvents, DEFAULT_OSD
from backend.service import DeviceService
from backend.domain import ApiError
from desktop.battery_osd import BatteryOSD, card


def device(level, charging, key="mouse", **telemetry):
    return dict(id=key, name=key, kind="mouse", connection="connected", batteryPercent=level,
                telemetry=dict(charging=charging, **telemetry))


class BatteryOsdTests(unittest.TestCase):
    def track(self, samples):
        tracker = BatteryEvents()
        return [event.event for sample in samples for event in tracker.update(sample)]

    def test_levels_cross_once_even_if_skipped_or_noisy(self):
        self.assertEqual(self.track([[device(n, False)] for n in (21,20,21,20,10,11,10,5,6,5)]),
                         ["low20","low10","critical5"])
        self.assertEqual(self.track([[device(50,False)], [device(4,False)]]), ["critical5"])

    def test_charging_and_full_transitions(self):
        self.assertEqual(self.track([[device(n,c)] for n,c in
            ((30,False),(30,True),(18,True),(99,True),(100,True),(100,False),(99,False),(92,False))]),
            ["charging","full"])
        self.assertEqual(self.track([[device(n,c,chargeComplete=full)] for n,c,full in
            ((99,True,False),(100,True,False),(100,True,True),(100,False,False))]),
            ["full","unplugged"])

    def test_missing_samples_and_reconnect_rebaseline(self):
        self.assertFalse(self.track([[device(21,False)], [device(None,False)], [device(19,False)],
                                    [], [device(10,True)], [device(8,None)], [device(5,False)]]))
        self.assertFalse(self.track([[device(94,True,batteryMillivolts=4120)],
                                     [device(100,True,batteryMillivolts=4220)]]))

    def test_short_cable_gap_delivers_both_edges_and_long_sleep_rebaselines(self):
        clock = Mock(return_value=0)
        tracker = BatteryEvents(grace_seconds=15, clock=clock)
        self.assertFalse(tracker.update([device(99, False, transport="wireless")]))
        for t, value, transport, expect in ((3,True,"wired","charging"),(7,False,"wireless","unplugged")):
            clock.return_value = t
            self.assertFalse(tracker.update([]))
            reading = [device(100, value, transport=transport)]
            self.assertEqual([e.event for e in tracker.update(reading)], [expect])
            self.assertFalse(tracker.update(reading))
        clock.return_value = 80
        self.assertFalse(tracker.update([device(95, True)]))

    def test_presence_samples_notify_without_full_scans_or_reconnects(self):
        from hardware.runtime import HardwareManager
        from desktop.tray import TrayController
        from hardware.runtime import BOLT_HIDPP, G733_HIDPP
        manager = HardwareManager()
        manager._hid = Mock()
        with patch("desktop.tray_icon.WindowsTrayIcon"):
            tray = TrayController(Mock(), Mock())
        tray.icon.osd.submit = Mock()
        manager.watch_batteries(tray.battery_sample)
        manager._keyboard = 1
        interfaces = [dict(vendor_id=v,product_id=p,usage_page=u,usage=k,path=str(k).encode())
                      for v,p,u,k in (BOLT_HIDPP,G733_HIDPP)]
        manager._hid.enumerate.return_value = interfaces
        with patch("hardware.runtime.HidppReader") as reader, patch.object(manager, "_scan") as scan:
            reader.return_value.adc_battery.side_effect = [(44,False,3700),(45,True,3720),(44,False,3700)]
            reader.return_value.battery.side_effect = [(68,True),(68,False),(69,True)]
            for _ in range(3):
                manager._presence_state()
            scan.assert_not_called()
        events = [(call.args[0].kind,call.args[0].event) for call in tray.icon.osd.submit.call_args_list]
        self.assertEqual(events,[("headset","charging"),("keyboard","unplugged"),
                                 ("headset","unplugged"),("keyboard","charging")])

    def test_queue_filters_and_preview_preferences(self):
        osd = BatteryOSD(Mock())
        first = BatteryEvent("charging","One","mouse",60)
        second = BatteryEvent("critical5","Two","keyboard",5)
        self.assertTrue(osd.submit(first,"tr"))
        self.assertTrue(osd.submit(second,"tr"))
        self.assertFalse(osd.submit(first,"tr"))
        self.assertEqual([e for e,_ in osd.queue], [first,second])
        osd.configure(dict(DEFAULT_OSD, charging=False))
        self.assertEqual([e for e,_ in osd.queue], [second])
        osd.configure(dict(DEFAULT_OSD, enabled=False))
        self.assertFalse(osd.queue)
        self.assertFalse(osd.submit(second,"tr"))

    def test_settings_persistence_and_failed_write(self):
        with TemporaryDirectory() as directory:
            service = DeviceService(directory)
            try:
                configure = Mock()
                service.bind_osd(configure, lambda key: key == "full")
                saved = dict(DEFAULT_OSD,low20=False)
                service.update_preferences({"batteryOsd":saved})
                configure.assert_called_with(saved)
                self.assertEqual(service.test_osd({"event":"full"}), {"queued":True})
                with self.assertRaises(ApiError):
                    service.test_osd({"event":"bad"})
                with patch.object(service,"_save",side_effect=OSError), self.assertRaises(OSError):
                    service.update_preferences({"batteryOsd":DEFAULT_OSD})
                self.assertEqual(service.preferences()["batteryOsd"],saved)
            finally:
                service.close()
            reopened=DeviceService(directory)
            try:
                self.assertEqual(reopened.preferences()["batteryOsd"],saved)
            finally:
                reopened.close()

    def test_bolt_push_events_and_poll_share_the_keyboard_baseline(self):
        from hardware.runtime import HardwareManager
        from hardware.hidpp import HidppReader
        from threading import Event
        manager = HardwareManager()
        manager._keyboard = 1
        handle, stop = Mock(), Event()
        reader = HidppReader(handle, 1)
        reader.name = Mock(return_value="MX Keys Mini for Business")
        reader.feature = Mock(return_value=7)
        reader.query = Mock(return_value=bytes([65,8,0,0]))
        packets = iter(bytes(row) for row in ((17,2,7,0,65,8,1,1),(17,1,7,8,65,8,1,1),
                                              (17,1,7,0,65,8,1,1),(17,1,7,0,65,8,1,1),(17,1,7,0,65,8,0,0)))
        def receive(*args):
            packet = next(packets, None)
            if packet is None:
                stop.set()
            return packet or b""
        handle.read.side_effect = receive
        events, tracker = [], BatteryEvents()
        with patch("hardware.runtime.HidppReader",return_value=reader):
            manager._keyboard_battery_session(handle,1,lambda sample: events.extend(tracker.update(sample)),stop)
        self.assertEqual([event.event for event in events],["charging","unplugged"])

    def test_keyboard_full_and_unknown_percentage(self):
        from hardware.hidpp import HidppReader
        reader = HidppReader(None, 1)
        reader.feature = Mock(return_value=1)
        reader.query = Mock(side_effect=[bytes([100, 8, 3]), bytes([0, 4, 1]), bytes([35, 2, 6])])
        self.assertEqual(reader.battery(), (100, True))
        self.assertIs(reader.charge_complete, True)
        self.assertEqual(reader.battery(), (None, True))
        self.assertEqual(reader.battery(), (35, None))
        self.assertIsNone(reader.charge_complete)

    def test_fades_in_place_on_primary_display(self):
        osd = BatteryOSD(Mock())
        osd.submit(BatteryEvent("full", "Keyboard", "keyboard", 100), "en")
        with patch("desktop.battery_osd.user") as user, patch("desktop.battery_osd.paint_layer") as paint, \
                patch("desktop.battery_osd.time.monotonic", side_effect=[100, 100.12, 101, 103.25, 103.39]):
            user.CreateWindowExW.return_value = 1
            user.GetDpiForWindow.return_value = 96
            user.MonitorFromWindow.return_value = 2
            for _ in range(5):
                osd.tick(3)
            user.MonitorFromWindow.assert_called_once_with(None, 1)
            positions = {call.args[2:4] for call in user.SetWindowPos.call_args_list}
            self.assertEqual(len(positions), 1)
            start, entering, hold, leaving, end = [call.kwargs["opacity"] for call in paint.call_args_list]
            self.assertTrue(start < entering < hold == 255)
            self.assertTrue(hold > leaving > end)

    def test_card_transparency_scaling_and_icons(self):
        images=[card(BatteryEvent("full","Demo",kind,100),"tr",144) for kind in ("mouse","keyboard","headset")]
        self.assertEqual(images[0].size,(465,120))
        self.assertEqual(images[0].getpixel((0,0))[3],0)
        self.assertEqual(len({im.tobytes() for im in images}),3)


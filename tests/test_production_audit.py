"""Production audit regressions using isolated stores, fake HID and simulated devices."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from tempfile import TemporaryDirectory
from threading import Event, RLock
import unittest
from unittest.mock import Mock, patch

from backend.battery_events import BatteryEvent
from backend.cs2 import CS2Profile
from backend.cs2_animation import zone_frame
from backend.domain import ApiError
from backend.service import DeviceService
from backend.server import LocalServer
from backend.tests.test_cs2_effects import round_state
from desktop.battery_osd import BatteryOSD
from desktop.tray import TrayController
from hardware import DeviceError
from hardware.hidpp import HidppReader
from hardware.runtime import HardwareManager
from tests import test_peripheral_integrity as ui


class ProductionAuditTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def service(self, **kwargs):
        service = DeviceService(self.root, **kwargs)
        self.addCleanup(service.close)
        return service

    def test_unreadable_stores_preserved_and_telemetry_available(self):
        for file in ('profiles.json', 'profiles.creating', 'profiles.resetting', 'simulation-settings.json',
                     'assignments.simulation.json'):
            with self.subTest(file=file):
                path = self.root / file
                path.write_text('{', encoding='utf8')
                service = self.service(recover_stores=True)
                self.assertEqual(len(service.snapshot()['devices']), 3)
                with self.assertRaises(ApiError):
                    service.clear_data()
                self.assertEqual(path.read_text(encoding='utf8'), '{')
                service.close()
                path.unlink()

    def test_invalid_url_and_failed_runner_do_not_reroute(self):
        runner = Mock()
        runner.status.return_value = {}
        service = self.service(automation_service=runner)
        service.provider.assign_control = Mock()
        runner.enable.side_effect = RuntimeError('unavailable')
        for action in ({'type': 'url', 'url': 'https://example.org:abc/'}, {'type': 'media', 'key': 'next'}):
            with self.assertRaises(ApiError):
                service.automation.save('aerox-3', 'dpi', action)
        service.provider.assign_control.assert_not_called()
        self.assertFalse(service.automation.state()['devices']['aerox-3']['assignments'])
        self.assertFalse(json.loads(service._assignments_path.read_text()))

    def test_interleaved_keyboard_events_during_query(self):
        manager, handle, stop = HardwareManager(), Mock(), Event()
        manager._keyboard = 1
        packets = iter(bytes([0x11, 1, 4, fn, 65, 8, charging])
                       for fn, charging in [(0, 1), (0, 0), (0x18, 0)])
        def read(*_):
            packet = next(packets, None)
            if packet is None:
                stop.set()
            return packet or []
        handle.read.side_effect = read
        handle.write.side_effect = len
        observed = []
        with patch.object(HidppReader, 'name', return_value='MX Keys Mini'), patch.object(HidppReader, 'feature', return_value=4):
            manager._keyboard_battery_session(handle, 1, lambda devices: observed.append(devices[0]['telemetry']['charging']), stop)
        self.assertEqual(observed[:2], [True, False])
        self.assertIs(observed[-1], False)

    def test_osd_keeps_order_of_real_changes(self):
        osd = BatteryOSD(lambda: None)
        a = BatteryEvent('charging', 'Keyboard', 'keyboard', 65)
        b = BatteryEvent('unplugged', 'Keyboard', 'keyboard', 65)
        self.assertEqual([osd.submit(e, 'en') for e in (a, b, a, a)], [True, True, True, False])
        self.assertEqual([e for e, _ in osd.queue], [a, b, a])

    def test_failed_dpi_write_keeps_previous_button_edge(self):
        manager = HardwareManager()
        manager._writer = Mock()
        dpi = manager.dpi_events
        dpi.write(800, 'action')
        dpi.consume([0xad, 2, 1, 9, 9], {9: 800})
        manager._writer.set_setting.side_effect = DeviceError('offline')
        with self.assertRaises(DeviceError):
            dpi.write(1600, 'action')
        self.assertEqual(dpi.observed[0], 800)
        self.assertTrue(dpi.consume([0xad, 2, 0, 9, 9], {9: 800}))

    def test_disk_error_precedes_native_effect_and_native_error_rolls_back(self):
        startup = Mock(available=True)
        service = self.service(autostart=startup)
        with patch.object(service, '_save', side_effect=ApiError(500, 'persistence_failed', 'disk')):
            with self.assertRaises(ApiError):
                service.update_preferences({'startWithWindows': True, 'mouseIdleMinutes': 15})
        startup.set.assert_not_called()
        service.update_preferences({'trayBatteryIndicators': True})
        native = Mock()
        service.bind_battery_indicators(native)
        native.side_effect = [OSError('native'), None]
        with self.assertRaises(ApiError):
            service.update_preferences({'trayBatteryIndicators': False})
        self.assertTrue(service.preferences()['trayBatteryIndicators'])
        self.assertTrue(json.loads(service._preferences_path.read_text()).get('trayBatteryIndicators', True))
        native.assert_called_with(True)

    def test_stored_invalid_idle_minutes_use_default(self):
        for invalid in (True, 0, -1, 1.5, 2**50):
            (self.root / 'preferences.simulation.json').write_text(json.dumps({'mouseIdleMinutes': invalid, 'mouseLightIdle': True}))
            service = self.service()
            callback = Mock()
            service.bind_mouse_idle(callback)
            callback.assert_called_once_with(True, 30)
            self.assertEqual(service.preferences()['mouseIdleMinutes'], 30)
            service.close()

    def test_blocked_device_read_allows_unrelated_preference_save(self):
        service = self.service()
        entered, release = Event(), Event()
        previous = service.provider.devices
        def slow():
            entered.set()
            release.wait(5)
            return previous()
        with patch.object(service.provider, 'devices', slow), ThreadPoolExecutor(2) as pool:
            reading = pool.submit(service.devices)
            try:
                self.assertTrue(entered.wait(2))
                saving = pool.submit(service.update_preferences, {'language': 'en'})
                self.assertEqual(saving.result(timeout=2)['language'], 'en')
            finally:
                release.set()
            self.assertEqual(len(reading.result()), 3)

    def test_receiver_stays_attached_while_devices_power_down(self):
        manager = HardwareManager()
        unchanged = frozenset()
        manager._presence_state = Mock(side_effect=[(unchanged, True, True), (unchanged, False, False)])
        stop, callback = Mock(), Mock()
        stop.wait.side_effect = [False, True]
        manager._watch_presence(callback, stop)
        callback.assert_called_once()
        self.assertEqual(set(callback.call_args.args[0]), {'aerox-3', 'g733'})

    def test_cached_snapshot_detects_external_profile_edit(self):
        service = self.service()
        service.create_profile({'name': 'A'})
        first = service.snapshot()
        self.assertEqual(first['profiles'][0]['name'], 'A')
        self.assertNotIn('profiles', service.snapshot(first['profilesVersion']))
        profiles = json.loads(service._path.read_text(encoding='utf8'))
        profiles[0]['name'] = 'A plus'
        service._save(profiles)
        later = service.snapshot(first['profilesVersion'])
        self.assertEqual(later['profiles'][0]['name'], 'A plus')
        self.assertNotEqual(first['profilesVersion'], later['profilesVersion'])

    def test_disabled_taskbar_does_not_query_devices(self):
        tray = TrayController.__new__(TrayController)
        tray.stopped, tray.ready, tray._check = Event(), Event(), Mock()
        tray.hardware, tray._battery_indicators, tray.read_devices = True, False, Mock()
        tray._check.wait.side_effect = lambda _: tray.stopped.set()
        tray._monitor(Mock())
        tray.read_devices.assert_not_called()

    def test_http_capacity_is_released_after_a_worker_finishes(self):
        server = LocalServer(('127.0.0.1', 0), Mock(), bind_and_activate=False)
        self.addCleanup(server.server_close)
        with patch.object(ThreadingMixIn, 'process_request') as start, patch.object(server, 'shutdown_request') as close:
            for i in range(25):
                server.process_request(i, None)
            self.assertEqual(start.call_count, 24)
            close.assert_called_once_with(24)
            with patch.object(ThreadingMixIn, 'process_request_thread', side_effect=OSError('client closed')):
                with self.assertRaises(OSError):
                    server.process_request_thread(0, None)
            server.process_request(25, None)
            start.assert_called_with(25, None)

    def test_team_preview_starts_from_previous_zone(self):
        engine = CS2Profile(Mock(mode='simulation', _lock=RLock()), self.root)
        engine.clock_offset = 0
        engine.selected = True
        with engine.condition:
            for device, manager in engine.managers.items():
                manager.feed(dict(round_state(), team='CT'), 1, engine.by_device[device])
            engine.render(1)
        previous = engine.overlay['devices']['aerox-3']
        with patch('backend.cs2.time.monotonic', return_value=3):
            preview = engine.preview({'device': 'aerox-3', 'event': 'T', 'profile': engine.settings})
        for zone in ('front', 'middle', 'rear'):
            self.assertEqual(zone_frame(preview, zone, 3), zone_frame(previous, zone, 3))
        self.assertNotEqual(zone_frame(preview, 'front', 4), zone_frame(previous, 'front', 4))

    def test_simulated_dpi_persists_without_first_creating_a_profile(self):
        service = self.service()
        service.update('aerox-3', {'dpi': 1600})
        service.close()
        reopened = self.service()
        mouse = next(d for d in reopened.devices() if d['id'] == 'aerox-3')
        self.assertEqual(mouse['settings']['dpi'], 1600)

    def test_interrupted_install_rolls_back_whole_release(self):
        spec = importlib.util.spec_from_file_location('publisher', Path(__file__).resolve().parents[1] / 'packaging/install_release.py')
        publisher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(publisher)
        release, dest = self.root / 'new', self.root / 'installed'
        for folder, value in ((release, 'new'), (dest, 'old')):
            for name in (publisher.EXE, publisher.ENTRY):
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
        original = publisher.os.replace
        def fail_publish(src, target):
            if Path(src).name == 'release' and target == dest:
                raise PermissionError('file in use')
            return original(src, target)
        with patch.object(publisher.os, 'replace', side_effect=fail_publish):
            with self.assertRaises(PermissionError):
                publisher.install(release, dest)
        for name in (publisher.EXE, publisher.ENTRY):
            self.assertEqual((dest / name).read_text(), 'old')
        transaction = dest.with_name('.installed.install-transaction')
        # Simulate process death immediately after the old directory was moved.
        original(dest, transaction / 'previous')
        (transaction / 'release').mkdir()
        (transaction / 'release' / 'partial').write_text('incomplete')
        with patch.object(publisher.os, 'replace', side_effect=fail_publish):
            with self.assertRaises(PermissionError):
                publisher.install(release, dest)
        self.assertEqual((dest / publisher.ENTRY).read_text(), 'old')
        publisher.install(release, dest)
        self.assertEqual((dest / publisher.EXE).read_text(), 'new')


class ProductionInterfaceTests(unittest.TestCase):
    setUp = ui.InterfaceIntegrityTests.setUp
    button = ui.InterfaceIntegrityTests.button

    def test_failed_profile_creation_preserves_name(self):
        self.button('Profiles').click()
        name = self.page.get_by_role('textbox', name='Profile name')
        name.fill('Unsent')
        def reject(route):
            if route.request.method == 'POST':
                route.fulfill(status=500, json={'error': {'code': 'persistence_failed', 'message': 'Disk busy'}})
            else:
                route.continue_()
        self.page.route('**/profiles', reject)
        name.press('Enter')
        self.expect(self.page.get_by_role('alert').first).to_be_visible()
        self.expect(name).to_have_value('Unsent')

    def test_assignment_arrows_move_focus_and_selection(self):
        self.page.locator('.device-card').filter(has_text='Aerox').click()
        self.button('DPI button').click()
        radios = self.page.get_by_role('radio')
        first = radios.first
        first.focus()
        first.press('ArrowRight')
        self.expect(radios.nth(1)).to_be_focused()
        self.expect(radios.nth(1)).to_be_checked()
        radios.nth(1).press('ArrowLeft')
        self.expect(first).to_be_checked()

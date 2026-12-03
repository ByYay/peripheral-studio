"""Second-pass integrity regressions. All transports and Windows inputs are doubles."""
import os
import sys
import threading
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from automation.test_windows import FakeInput
from automation.windows import WindowsAutomation
from backend.domain import ApiError
from backend.light_sync import DEFAULT
from backend.service import DeviceService
from backend.tests.test_service import RecordingHardware
from backend.battery_events import BatteryEvents
from hardware import DPI_BUTTON_MAPPINGS, DeviceError, PeripheralAPI
from hardware.runtime import HardwareManager
from tests.test_real_integration import SyntheticAutomation, SyntheticHardware


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.object(DeviceService, '_watch_devices', lambda s: None))
        self.stack.enter_context(patch.object(DeviceService, '_watch_rules_if_needed', lambda s: None))

    def service(self, **kwargs):
        service = DeviceService(self.directory, **kwargs)
        self.stack.callback(service.close)
        return service

    def manager(self):
        manager = HardwareManager()
        manager._hid = Mock()
        manager._writer = Mock()
        manager._writer.color_session.side_effect = lambda _: nullcontext(Mock())
        manager.sync_player.thread = Mock()
        return manager

    def test_partial_overlay_animates_unselected_mouse_zones(self):
        from hardware.runtime import AEROX_ZONES
        manager = self.manager()
        player = manager.sync_player
        manager._aerox_lighting.update(lightingEffect="rainbow", lightingBrightness=50)
        local = dict(effect="static", colors=["#ff0000"], spectrum=False, seconds=4, zones=["front"])
        player.configure(dict(DEFAULT, local={"aerox-3":[local]}))
        send = Mock()
        with patch.object(player,"open",return_value=send):
            for t in (1,2):
                with patch("hardware.sync_player.time.monotonic",return_value=t):
                    player.tick()
                expected = manager._aerox_animation_frame(manager._aerox_lighting,t)
                for zone in ("middle","rear"):
                    send.assert_any_call((zone,),expected[zone])
                send.reset_mock()
        manager._aerox_lighting.update(lightingBrightness=0)
        player.tick()
        for zone in AEROX_ZONES:
            send.assert_any_call((zone,), "#000000")

    def test_failed_routing_retries_only_pending_and_uses_latest(self):
        hardware = SyntheticHardware()
        hardware.items[0].status = {"code":"connected"}
        service = self.service(mode="hardware",provider=hardware,automation_service=SyntheticAutomation())
        for control in ("F4","F5"):
            service.automation.save("mx-keys-mini",control,{"type":"media","key":"mute"})
        with patch.object(hardware,"assign_control",side_effect=[OSError("offline"),None,None]) as route:
            service.restore_settings()
            service.restore_settings()
            service.restore_settings()
            self.assertEqual([c.args[1] for c in route.call_args_list],["F4","F5","F4"])
        service.devices_changed(["mx-keys-mini"])
        with patch.object(hardware,"assign_control",side_effect=[OSError("timeout"),None,None]) as route:
            service.restore_settings()
            service.automation.save("mx-keys-mini","F4",{"type":"disabled"})
            service.restore_settings()
            self.assertEqual(route.call_count,3)
            self.assertEqual(route.call_args.args[2],"disabled")

    def test_failed_rule_and_lighting_edits_remain_unpublished(self):
        service = self.service()
        desk = service.create_profile({"name":"Desk"})
        app = service.create_profile({"name":"App","kind":"automatic","trigger":{"type":"app","apps":["old.exe"]}})
        service.activate(desk["id"])
        with patch.object(service,"_save",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                service.update_profile(app["id"],{"trigger":{"type":"app","apps":["new.exe"]}})
            with self.assertRaises(OSError):
                service.set_light_sync(dict(DEFAULT,enabled=True))
        self.assertEqual(service._profile(desk["id"])["lighting"],DEFAULT)
        service.check_rules(apps=frozenset(["new.exe"]))
        self.assertEqual(service.profile_state()["activeProfileId"],desk["id"])

    def test_stale_process_scan_cannot_apply_a_replaced_rule(self):
        service = self.service()
        desk = service.create_profile({"name":"Desk"})
        app = service.create_profile({"name":"App","kind":"automatic","trigger":{"type":"app","apps":["old.exe"]}})
        service.activate(desk["id"])
        entered,release = threading.Event(),threading.Event()
        def scan():
            entered.set()
            release.wait(3)
            return frozenset(["old.exe"])
        with patch("backend.profile_rules.running_apps",side_effect=scan):
            worker = threading.Thread(target=service.check_rules)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                service.update_profile(app["id"],{"trigger":{"type":"app","apps":["new.exe"]}})
            finally:
                release.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(service.profile_state()["activeProfileId"],desk["id"])

    def test_last_profile_lights_survive_deletion_and_restart(self):
        service = self.service()
        profile = service.create_profile({"name":"Desk"})
        config = dict(DEFAULT,enabled=True,effect="static",colors=["#0000ff"])
        service.set_light_sync(config)
        service.update("aerox-3",{"dpi":1400})
        service.delete_profile(profile["id"])
        self.assertEqual(service.light_sync(),config)
        service.close()
        restarted = self.service()
        self.assertEqual(restarted.light_sync(),config)
        mouse = next(d for d in restarted.devices() if d["id"] == "aerox-3")
        self.assertEqual(mouse["settings"]["dpi"],1400)
        self.assertIsNone(restarted.profile_state()["activeProfileId"])

    def test_interrupted_deletion_recovers_original_active_profile(self):
        service = self.service()
        desk = service.create_profile({"name":"Desk"})
        app = service.create_profile({"name":"App","kind":"automatic","trigger":{"type":"app","apps":["a.exe"]}})
        save = service._save
        def crash(data,path=None):
            if path is None:
                raise SystemExit("power loss before replacing profile list")
            save(data,path)
        with patch.object(service,"_save",side_effect=crash), self.assertRaises(SystemExit):
            service.delete_profile(app["id"])
        restarted = self.service()
        self.assertEqual(restarted.profile_state()["activeProfileId"],app["id"])
        self.assertEqual({p["id"] for p in restarted.profiles()},{desk["id"],app["id"]})

    def test_01_write_only_mapping_preserves_other_buttons(self):
        api = PeripheralAPI(allow_unverified_writes=True)
        with patch.object(api, '_open') as opened:
            for mapping in DPI_BUTTON_MAPPINGS.values():
                with self.assertRaises(DeviceError):
                    api.set_setting('aerox-3', 'buttons_mapping', mapping)
            opened.assert_not_called()

    def test_02_missing_file_does_not_disable_valid_bindings(self):
        def runner():
            with patch('automation.windows.Win32Input', return_value=FakeInput()):
                return WindowsAutomation(lambda _: None)
        target = self.directory / 'file.txt'
        target.touch()
        service = self.service(provider=SyntheticHardware(), automation_service=runner())
        service.automation.save('mx-keys-mini','F4',{'type':'open','path':str(target)})
        service.automation.save('aerox-3','dpi',{'type':'media','key':'mute'})
        service.close()
        target.unlink()
        automation = runner()
        service = self.service(provider=SyntheticHardware(), automation_service=automation)
        self.assertTrue(automation.status()['enabled'])
        state = service.automation.state()
        self.assertTrue(state['error'])
        self.assertIn('F4', state['devices']['mx-keys-mini']['assignments'])

    def test_03_disk_failure_precedes_physical_write(self):
        hardware = RecordingHardware()
        service = self.service(mode='hardware',provider=hardware)
        service.update('aerox-3',{'dpi':800})
        service.create_profile({'name':'A'})
        save = service._save
        def fail_profile(payload,path=None):
            if path is None:
                raise ApiError(500,'persistence_failed','disk full')
            save(payload,path)
        hardware.applied.clear()
        with patch.object(service,'_save',side_effect=fail_profile), self.assertRaises(ApiError):
            service.update('aerox-3',{'dpi':1600})
        self.assertEqual(hardware.applied,[])
        self.assertEqual(service._read_desired()['aerox-3']['dpi'],800)

    def test_04_new_connection_replays_after_stale_completion(self):
        hardware = RecordingHardware()
        service = self.service(mode='hardware',provider=hardware)
        service.update('aerox-3',{'dpi':1600})
        entered, release = threading.Event(), threading.Event()
        def gate(device):
            if device == 'aerox-3':
                entered.set()
                release.wait(3)
        with patch.object(service.automation,'reapply',side_effect=gate):
            worker = threading.Thread(target=service.restore_settings)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                service.devices_changed(['aerox-3'])
            finally:
                release.set()
                worker.join(3)
        hardware.applied.clear()
        service.restore_settings()
        self.assertIn({'aerox-3':{'dpi':1600}}, hardware.applied)

    def test_05_first_frame_honors_shared_zero(self):
        m = self.manager()
        m.sync_player.configure(dict(DEFAULT,enabled=True,brightness=0))
        m.set_mouse_light_idle(False)
        self.assertEqual([c.args[2] for c in m._writer.set_setting.call_args_list],['#000000']*3)

    def test_06_offline_mouse_restore_survives_restart(self):
        path = self.directory / 'headset-restore.json'
        m = self.manager()
        p = m.sync_player
        p.bind_restore_store(path)
        p.configure(dict(DEFAULT,enabled=True,zones={'aerox-3':['front'],'g733':[]}))
        m._writer.set_setting.side_effect = OSError('offline')
        p.configure(DEFAULT)
        m = self.manager()
        m._aerox_lighting.update(lightingColor='#112233')
        m.sync_player.bind_restore_store(path)
        m.sync_player.configure(DEFAULT)
        self.assertIn(('aerox-3','top_color','#112233'),[c.args for c in m._writer.set_setting.call_args_list])

    def test_reported_dpi_drift_restores_only_current_profile_dpi(self):
        hardware = RecordingHardware()
        service = self.service(mode='hardware', provider=hardware)
        service.update('aerox-3', {'dpi': 800, 'lightingBrightness': 60})
        service.restore_settings()
        hardware.applied.clear()
        service.restore_settings()
        self.assertFalse(any('aerox-3' in update for update in hardware.applied))
        devices = hardware.devices()
        next(d for d in devices if d.id == 'aerox-3').telemetry.update(reportedDpi=1600, dpiNeedsRestore=True)
        with patch.object(hardware, 'devices', return_value=devices):
            service.restore_settings()
        self.assertEqual([item for item in hardware.applied if 'aerox-3' in item],
                         [{'aerox-3': {'dpi': 800}}])

    def test_07_clear_retries_defaults_after_restart(self):
        hardware = SyntheticHardware()
        service = self.service(provider=hardware,automation_service=SyntheticAutomation())
        service.automation.save('aerox-3','dpi',{'type':'media','key':'mute'})
        with patch.object(hardware,'assign_control',side_effect=OSError('offline')):
            service.clear_data()
        service.close()
        restarted = self.service(provider=hardware,automation_service=SyntheticAutomation())
        restarted.automation.reapply('aerox-3')
        self.assertEqual(hardware.routed[-1],('aerox-3','dpi','default'))

    def test_08_exit_releases_only_software_routing(self):
        for mode, expected in [('action',['dpi_pair','dpi']),('disabled',['dpi'])]:
            manager = self.manager()
            manager.dpi_events.target = 800
            manager.dpi_events.path = b'event'
            with patch.object(manager.dpi_events, 'attach'), patch('hardware.aerox_dpi.hid_interfaces'):
                manager.set_aerox_dpi_button(mode)
            manager.close()
            self.assertEqual([c.args for c in manager._writer.set_setting.call_args_list],
                             [('aerox-3', setting, 800) for setting in expected])

    def test_09_failed_create_preserves_committed_list_and_state(self):
        service = self.service()
        a = service.create_profile({'name':'A'})
        with patch.object(service,'_write_state',side_effect=OSError('full')),self.assertRaises(OSError):
            service.create_profile({'name':'B'})
        for state in (service,self.service()):
            self.assertEqual(state.profiles(),[a])
            self.assertEqual(state.profile_state()['activeProfileId'],a['id'])

    def test_crash_between_profile_list_and_state_recovers_on_start(self):
        service = self.service()
        a = service.create_profile({'name': 'A'})
        # SystemExit bypasses normal Exception rollback, like losing the process.
        with patch.object(service, '_write_state', side_effect=SystemExit), self.assertRaises(SystemExit):
            service.create_profile({'name': 'Uncommitted'})
        reopened = self.service()
        self.assertEqual(reopened.profiles(), [a])
        self.assertEqual(reopened.profile_state()['activeProfileId'], a['id'])

    def test_success_after_failed_command_delivers_latest_combined_target(self):
        hardware = RecordingHardware()
        service = self.service(mode='hardware', provider=hardware)
        service.create_profile({'name': 'Desk'})
        hardware.failures = 1
        with self.assertRaises(ApiError):
            service.update('aerox-3', {'dpi': 1600})
        service.update('aerox-3', {'lightingBrightness': 25})
        self.assertEqual(hardware.applied[-1]['aerox-3']['dpi'], 1600)
        self.assertEqual(hardware.applied[-1]['aerox-3']['lightingBrightness'], 25)

    def test_10_rule_override_survives_until_rule_ends(self):
        service = self.service()
        a = service.create_profile({'name':'A'})
        b = service.create_profile({'name':'B','kind':'automatic','trigger':{'type':'app','apps':['game.exe']}})
        service.check_rules(apps={'game.exe'})
        service.activate(a['id'])
        service.close()
        restarted = self.service()
        restarted.check_rules(apps={'game.exe'})
        self.assertEqual(restarted.profile_state()['activeProfileId'],a['id'])
        restarted.check_rules(apps=set())
        restarted.check_rules(apps={'game.exe'})
        self.assertEqual(restarted.profile_state()['activeProfileId'],b['id'])

    def test_13_late_receiver_slot_is_eventually_scanned(self):
        m = self.manager()
        now = [0.]
        class Reader:
            def __init__(self,handle,slot):
                self.slot = slot
            def name(self):
                if self.slot == 6:
                    return 'MX Keys Mini'
                now[0] += .5
                raise TimeoutError()
            def battery(self):
                return 75,False
        interfaces = [dict(vendor_id=0x046d,product_id=0xc548,usage_page=0xff00,usage=2,path=b'bolt')]
        with patch('hardware.runtime.time.monotonic',side_effect=lambda:now[0]), patch(
                'hardware.runtime.hid_interfaces',return_value=interfaces),patch('hardware.runtime.HidppReader',Reader),patch.object(
                m,'_backlight_state',side_effect=TimeoutError()),patch.object(m,'_fn_keys',side_effect=TimeoutError()):
            self.assertTrue(any(d['id']=='mx-keys-mini' for _ in range(2) for d in m._scan()))

    def test_padded_windows_output_reports_allow_mouse_discovery(self):
        vendor = Path(__import__('hardware').__file__).parent / 'vendor'
        with patch.object(sys, 'path', [str(vendor), *sys.path]):
            from rivalcfg.mouse import Mouse
            from rivalcfg.devices import aerox3_wireless_wired, aerox3_wireless_wireless
        for profile in (aerox3_wireless_wired.profile, aerox3_wireless_wireless.profile):
            transport = Mock()
            transport.write.return_value = 65  # HIDAPI padded the two-byte battery request.
            transport.read.return_value = [0, 11]
            manager = HardwareManager()
            manager._hid = Mock()
            manager._hid.enumerate.return_value = [
                dict(path=b'fake-aerox', vendor_id=0x1038, product_id=profile['models'][0]['product_id'])]
            with patch.object(manager._api, '_open', return_value=Mouse(transport, profile, Mock())):
                mouse = next(d for d in manager.enumerate_devices() if d['id'] == 'aerox-3')
            self.assertEqual(mouse['status']['code'], 'connected')
            self.assertEqual(mouse['batteryPercent'], 50)
            self.assertTrue(mouse['capabilities']['dpi'])
            transport.read.assert_called_once()

    def test_14_wired_incomplete_reports_fail(self):
        vendor = Path(__import__('hardware').__file__).parent / 'vendor'
        with patch.object(sys,'path',[str(vendor),*sys.path]):
            from rivalcfg.mouse import Mouse
            from rivalcfg.devices.aerox3_wireless_wired import profile
        api = PeripheralAPI(allow_unverified_writes=True)
        for length in (0,1):
            hid = Mock()
            hid.write.return_value = length
            with patch.object(api,'_open',return_value=Mouse(hid,profile,Mock())),self.assertRaises(OSError):
                api.set_setting('aerox-3','dpi',800)

    def test_late_timed_out_language_write_cannot_revert_newer_commit(self):
        service = self.service()
        metadata = {'languageSession': '5d38a979-e094-47bd-a29a-10b6b36c5154'}
        service.update_preferences(dict(metadata, language='en', languageSequence=2))
        service.update_preferences(dict(metadata, language='tr', languageSequence=1))
        self.assertEqual(self.service().language(), 'en')

    def test_17_charging_suppresses_low_alert(self):
        device = dict(id='mouse',name='mouse',connection='connected',batteryPercent=12,telemetry={'charging':True})
        alerts = BatteryEvents()
        self.assertEqual(alerts.update([device]),[])
        device['telemetry']['charging'] = False
        self.assertEqual([e.event for e in alerts.update([device])], ['unplugged'])

class InterfaceIntegrityTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright, expect
        from backend.server import create_server
        dist = Path(os.environ.get('UPM_TEST_DIST', 'frontend/dist')).resolve()
        if not (dist / 'index.html').exists():
            self.skipTest('Build frontend or set UPM_TEST_DIST')
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.startup = Mock(available=True)
        self.startup.enabled.return_value = False
        self.server = create_server(data_dir=directory.name, static_dir=dist, token='local-test',
                                    mode='simulation', autostart=self.startup)
        self.addCleanup(self.server.service.close)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.server.service.update_preferences({'language':'en'})
        self.server.service.update('aerox-3',{'lightingEffect':'rainbow','lightingSpeed':'fast'})
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch(channel='msedge',headless=True)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={'width':1440,'height':960})
        self.page.goto(f'http://127.0.0.1:{self.server.server_port}/#token=local-test')
        expect(self.page.locator('.device-card')).to_have_count(3)
        self.expect = expect

    def button(self,name):
        return self.page.get_by_role('button',name=name,exact=True)

    def open_light(self):
        self.page.locator('.device-card').filter(has_text='Aerox').click()
        self.button('Front light').click()

    def test_single_static_keeps_native_cycle_on_other_zones(self):
        self.open_light()
        self.expect(self.button("This light")).to_have_attribute("aria-pressed","true")
        self.button("Static").click()
        with self.page.expect_response(lambda r:r.request.method=="PUT" and r.url.endswith("/light-sync")) as result:
            self.button("Apply").click()
        self.assertTrue(result.value.ok)
        service = self.server.service
        mouse = next(d for d in service.devices() if d["id"]=="aerox-3")
        self.assertEqual(mouse["settings"]["lightingEffect"],"rainbow")
        local, = service.light_sync()["local"]["aerox-3"]
        self.assertEqual((local["effect"],local["zones"]),("static",["front"]))

    def test_rainbow_has_no_single_color_editor(self):
        self.button("Profiles").click()
        self.page.get_by_text("Device and event settings",exact=True).click()
        fields = self.page.locator(".cs2-fields")
        fields.get_by_label("Event",exact=True).select_option("ace")
        self.expect(fields.get_by_label("Color",exact=True)).to_have_count(0)
        fields.get_by_label("Animation",exact=True).select_option("pulse")
        self.expect(fields.get_by_label("Color",exact=True)).to_be_visible()

    def test_cs2_device_editor_preview_save_and_reset(self):
        self.button('Profiles').click()
        self.page.get_by_text('Device and event settings', exact=True).click()
        fields = self.page.locator('.cs2-fields')
        self.expect(fields.get_by_label('Smooth transitions')).to_be_checked()
        self.expect(fields.get_by_label('Team transition (ms)')).to_have_value('400')
        fields.get_by_label('Fade in (ms)').fill('280')
        fields.get_by_label('Event',exact=True).select_option('ace')
        fields.get_by_label('Test mode · preview only').check()
        self.button('Preview').click()
        self.expect(fields.locator('.cs2-preview span')).to_have_count(3)
        fields.get_by_label('Device',exact=True).select_option('mx-keys-mini')
        self.expect(fields.get_by_label('Color',exact=True)).to_have_count(0)
        self.button('Preview').click()
        self.expect(fields.locator('.cs2-preview span')).to_have_count(1)
        fields.get_by_label('Device',exact=True).select_option('g733')
        fields.get_by_label('Event',exact=True).select_option('kill')
        fields.get_by_label('Brightness (%)',exact=True).fill('35')
        with self.page.expect_response(lambda r: r.url.endswith('/cs2') and r.request.method == 'PUT') as saved:
            fields.get_by_role('button',name='Save',exact=True).click()
        self.assertTrue(saved.value.ok)
        config = self.server.service.cs2.view()['profile']
        self.assertEqual(config['transitions']['inMs'],280)
        self.assertEqual(config['overrides']['g733']['kill']['brightness'], 35)
        self.assertNotIn('kill',config['overrides']['aerox-3'])
        self.assertIsNone(self.server.service.cs2.overlay)
        self.button('Reset event to default').click()
        self.expect(fields.get_by_label('Brightness (%)',exact=True)).to_have_value('100')

    def test_11_native_period_survives_sync(self):
        self.open_light()
        self.button('Settings').click()
        toggle = self.page.get_by_role('switch',name='Sync lights')
        toggle.click()
        self.expect(toggle).to_be_checked()
        self.assertEqual(self.server.service.light_sync()['seconds']*6,3)

    def test_12_sync_preserves_unapplied_effect(self):
        self.open_light()
        self.button('Breathing').click()
        self.expect(self.button('Apply')).to_be_enabled()
        self.button('Settings').click()
        self.expect(self.page.get_by_role('switch',name='Sync lights')).to_be_disabled(timeout=1200)
        self.button('Close').click()
        self.expect(self.button('Apply')).to_be_enabled()
        self.expect(self.button('Breathing')).to_have_attribute('aria-pressed','true')

    def test_15_open_window_reflects_tray_startup(self):
        self.button('Settings').click()
        startup = self.page.get_by_role('switch').first
        self.expect(startup).to_be_enabled()
        self.startup.enabled.return_value = True
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.expect(startup).to_be_checked(timeout=4500)

    def test_16_latest_language_survives_a_delayed_write(self):
        service = self.server.service
        save = service.update_preferences
        first, release, second = threading.Event(), threading.Event(), threading.Event()
        def delayed(body):
            if body.get('language') == 'tr':
                first.set()
                release.wait(4)
            result = save(body)
            if body.get('language') == 'en':
                second.set()
            return result
        with patch.object(service,'update_preferences',side_effect=delayed):
            self.page.locator('.language-switch button').first.click()
            self.assertTrue(first.wait(2))
            self.button('English').click()
            try:
                self.assertFalse(second.wait(.4))
            finally:
                release.set()
            self.assertTrue(second.wait(3))
            self.assertEqual(service.language(),'en')

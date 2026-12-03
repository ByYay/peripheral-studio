"""Regression scenarios from the DPI audit. Device I/O always uses test doubles."""
from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, RLock, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend.cs2 import CS2Profile
from backend.cs2_animation import zone_frame
from backend.cs2_events import defaults, EventPriorityManager
from backend.domain import ApiError
from backend.light_sync import DEFAULT, plans
from backend.providers import HardwareProvider
from backend.service import DeviceService
from backend.tests.test_cs2_effects import round_state
from backend.tests.test_service import RecordingHardware
from desktop.tray_icon import WindowsTrayIcon
from hardware.runtime import HardwareManager
from hardware.test_runtime import FakeG733
from tests import test_peripheral_integrity as existing


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.object(DeviceService, '_watch_devices', lambda self: None))
        self.stack.enter_context(patch.object(DeviceService, '_watch_rules_if_needed', lambda self: None))

    def service(self, **options):
        svc = DeviceService(self.root, **options)
        self.stack.callback(svc.close)
        return svc

    def headset(self):
        m, fake = HardwareManager(), FakeG733()
        for method in ('_open', '_load'):
            self.stack.enter_context(patch.object(m, method, return_value=Mock()))
        for module in ('runtime', 'sync_player'):
            self.stack.enter_context(patch('hardware.' + module + '.HidppReader', return_value=fake))
        self.stack.enter_context(patch('hardware.runtime.time.sleep'))
        return m, fake

    def test_01_committed_profile_survives_locked_creation_journal_and_switch(self):
        svc = self.service()
        a = svc.create_profile({'name':'A'})
        unlink = Path.unlink
        def locked(path, *args, **kw):
            if path == svc._creation_path:
                raise PermissionError('journal busy')
            return unlink(path, *args, **kw)
        with patch.object(Path, 'unlink', locked):
            b = svc.create_profile({'name':'B'})
            svc.update('aerox-3', {'dpi':1600})
            svc.activate(a['id'])
        reopened = self.service()
        self.assertIn(b['id'],[p['id'] for p in reopened.profiles()])
        self.assertEqual(reopened._profile(b['id'])['settings']['aerox-3']['dpi'],1600)
        self.assertEqual(reopened.profile_state()['activeProfileId'],a['id'])

    def test_02_switch_rollback_even_if_state_cannot_be_read(self):
        svc = self.service()
        a = svc.create_profile({'name':'A'})
        b = svc.create_profile({'name':'B'})
        svc.update('aerox-3',{'dpi':1600})
        read = Path.read_text
        def inaccessible(path,*args,**kw):
            if path == svc._state_path:
                raise PermissionError('locked')
            return read(path,*args,**kw)
        with patch.object(svc,'_write_state',side_effect=PermissionError()), patch.object(Path,'read_text',inaccessible):
            with self.assertRaises(PermissionError):
                svc.activate(a['id'])
        self.assertEqual(svc.profile_state()['activeProfileId'],b['id'])
        self.assertEqual(svc.profile_state(),self.service().profile_state())

    def test_03_sparse_zone_edit_preserves_other_native_zones_and_saved_profile(self):
        svc = self.service()
        p = svc.create_profile({'name':'Desk'})
        m,fake = self.headset()
        m._writer = Mock()
        m._writer.set_setting.return_value = {'status':'sent'}
        colors = {'front':'#ff0000','middle':'#00ff00'}
        for zone,color in colors.items():
            values = {'lightingZones':{zone:color}}
            svc.update('aerox-3',values)
            m._apply_aerox(values)
        self.assertEqual([c.args[1:] for c in m._writer.set_setting.call_args_list],
                         [('top_color','#ff0000'),('middle_color','#00ff00')])
        self.assertEqual(svc._profile(p['id'])['settings']['aerox-3']['lightingZones'],colors)
        fake.states[1] = bytes([2,0,255,0]).ljust(11,b'\0')
        before = fake.states[0]
        m._apply_g733({'lightingZones':{'top':'#ff0000'}})
        self.assertEqual(fake.states[0],before)
        self.assertEqual([cmd[0] for cmd in fake.writes],[1])

    def test_04_unconfirmed_key_write_is_released_after_reconnect(self):
        m = HardwareManager()
        m._keyboard = 1
        m._load = Mock()
        m._start_listener = Mock()
        flag = {'active':False}
        m._set_reporting = lambda reader,index,control,target: flag.update(active=target)
        m._reporting = Mock(side_effect=[False,TimeoutError('readback lost')])
        m._sync_keys = lambda seconds, only=None: m._reconcile(None,1,only) if only else m._reconcile(None,1)
        with self.assertRaises(TimeoutError):
            m.set_key_diversion('F4',True)
        self.assertTrue(flag['active'])
        m._reporting = lambda *args:flag['active']
        m._sync_keys(0)
        self.assertFalse(flag['active'])

    def test_05_unreadable_preferences_prevent_partial_replacement(self):
        svc = self.service()
        svc.update_preferences({'mouseLightIdle':True,'mouseIdleMinutes':45,'language':'en'})
        before = svc._preferences_path.read_bytes()
        with patch.object(Path,'read_text',side_effect=PermissionError('busy')), self.assertRaises(ApiError):
            svc.update_preferences({'language':'tr'})
        self.assertEqual(svc._preferences_path.read_bytes(),before)
        self.assertEqual(svc.preferences()['language'],'en')

    def test_06_oversized_profile_repository_rejected_before_commit(self):
        svc = self.service()
        old = svc.create_profile({'name':'A'})
        # Valid Unicode app names, 16 per rule; a valid repository below the 100-profile limit.
        apps = [str(i)+'界'*246+'.exe' for i in range(16)]
        for i in range(99):
            before = svc._path.read_bytes()
            try:
                svc.create_profile({'name':str(i),'kind':'automatic','trigger':{'type':'app','apps':apps}})
            except ApiError as exc:
                self.assertEqual(exc.code,'profile_store_full')
                break
        else:
            self.fail('Expected encoded size limit')
        self.assertEqual(svc._path.read_bytes(),before)
        self.assertIn(old,self.service().profiles())

    def test_07_clear_failure_restores_profile_group_and_preserves_other_groups(self):
        svc = self.service()
        a = svc.create_profile({'name':'A'})
        svc.automation.save('aerox-3','dpi',{'type':'disabled'})
        svc.cs2.save({'profile':defaults(),'consent':False})
        unlink = Path.unlink
        def blocked(path,*args,**kw):
            if path == svc._state_path:
                raise PermissionError('locked')
            return unlink(path,*args,**kw)
        with patch.object(Path,'unlink',blocked), self.assertRaises((OSError,ApiError)):
            svc.clear_data()
        reopened = self.service()
        self.assertEqual(reopened.profiles(),[a])
        self.assertEqual(reopened.profile_state()['activeProfileId'],a['id'])
        self.assertTrue(reopened.cs2.path.exists())
        self.assertTrue(reopened.automation._path.exists())

    def test_07_interrupted_clear_recovers_assignments_profiles_and_cs2_before_startup(self):
        svc = self.service()
        a = svc.create_profile({'name':'Desk'})
        svc.automation.save('aerox-3','dpi',{'type':'disabled'})
        svc.cs2.save({'profile':defaults(),'consent':False})
        unlink = Path.unlink
        def crash(path,*args,**kw):
            if path == svc._reset_path:
                raise SystemExit('interrupted before commit')
            return unlink(path,*args,**kw)
        with patch.object(Path,'unlink',crash), self.assertRaises(SystemExit):
            svc.clear_data()
        reopened = self.service()
        self.assertEqual(reopened.profiles(),[a])
        self.assertEqual(reopened.automation.state()['devices']['aerox-3']['assignments']['dpi'],{'type':'disabled'})
        self.assertTrue(reopened.cs2.path.exists())

    def test_08_g733_native_edit_beneath_black_overlay_has_no_bright_writes(self):
        m,fake = self.headset()
        player = m.sync_player
        player.plans = plans(dict(DEFAULT,enabled=True,effect='static',brightness=0))
        player.plans.pop('aerox-3')
        player.tick()
        fake.writes.clear()
        m._apply_g733({'lightingColor':'#ff0000','lightingBrightness':100})
        player.tick()
        self.assertTrue(all(frame[2:5] == bytes(3) for frame in fake.writes))
        player.plans = {}
        player.restore_headset()
        self.assertEqual([s[1:4].hex() for s in fake.states],['ff0000','ff0000'])

    def test_10_failed_key_does_not_starve_other_keys_or_releases(self):
        m = HardwareManager()
        m._wanted = {'F4':None,'F5':None}
        m._released = {'F6'}
        flags = {'F5':False,'F6':True}
        def read(reader,index,key):
            if key=='F4':
                raise TimeoutError()
            return flags[key]
        m._reporting = read
        m._set_reporting = lambda reader,index,key,value: flags.update({key:value})
        with self.assertRaises(TimeoutError):
            m._reconcile(None,1)
        self.assertEqual(flags,{'F5':True,'F6':False})
        self.assertFalse(m._released)

    def test_11_close_invalidates_inflight_restore_before_provider_io(self):
        hardware = RecordingHardware()
        svc = self.service(mode='hardware',provider=hardware)
        svc.update('aerox-3',{'dpi':1600})
        svc.devices_changed(['aerox-3'])
        hardware.applied.clear()
        entered,release = Event(),Event()
        def gate(device_id,**kw):
            entered.set()
            release.wait(5)
        with patch.object(svc.automation,'reapply',side_effect=gate):
            t=Thread(target=svc.restore_settings)
            t.start()
            try:
                self.assertTrue(entered.wait(3))
                svc.close()
            finally:
                release.set()
                t.join(4)
        self.assertFalse(t.is_alive())
        self.assertEqual(hardware.applied,[])

    def test_12_restore_failure_publishes_pending_and_clears_it_after_retry(self):
        hardware = RecordingHardware()
        svc = self.service(mode='hardware',provider=hardware)
        svc.update('aerox-3',{'dpi':1600})
        svc.devices_changed(['aerox-3'])
        hardware.failures=1
        svc.restore_settings()
        self.assertEqual(svc.lighting_delivery().get('aerox-3'),'pending')
        svc.restore_settings()
        self.assertNotIn('aerox-3',svc.lighting_delivery())

    def test_13_final_round_fifth_kill_wins_over_match_result(self):
        events=defaults()['events']
        manager=EventPriorityManager()
        manager.feed(dict(round_state(phase='freezetime'),ctWins=0),0,events)
        manager.feed(dict(round_state(4),ctWins=0),1,events)
        manager.feed(dict(round_state(5,phase='over'),phase='gameover',ctWins=1,winner='CT'),2,events)
        self.assertEqual(manager.select(2,events)[0],'ace')

    def test_14_respawn_does_not_clear_an_active_ace(self):
        events=defaults()['events']
        events['respawn']['enabled']=True
        m=EventPriorityManager()
        for t,state in [(0,round_state(phase='freezetime')),(1,round_state(5)),(1.2,dict(round_state(5),hp=0)),
                        (2,dict(round_state(phase='freezetime'),number=2,hp=0)),
                        (2.25,dict(round_state(phase='freezetime'),number=2,hp=100))]:
            m.feed(state,t,events)
        self.assertEqual(m.select(3,events),('ace',1))
        self.assertNotEqual(m.select(6,events)[0],'ace')

    def test_15_continuous_preview_uses_same_envelope_as_live(self):
        engine=CS2Profile(Mock(mode='simulation',_lock=RLock()),self.root)
        engine.clock_offset=0
        engine.selected=True
        engine.settings['events']['low']['enabled']=True
        engine.refresh_events()
        with engine.condition:
            for at,state in [(1,round_state()),(2,dict(round_state(),hp=25))]:
                for device,manager in engine.managers.items():
                    manager.feed(state,at,engine.by_device[device])
                engine.render(at)
        track=engine.overlay['devices']['aerox-3']
        with patch('backend.cs2.time.monotonic',return_value=2):
            preview=engine.preview({'device':'aerox-3','event':'low','profile':engine.settings})
        for at in (2.1,3.02,3.3):
            self.assertEqual(zone_frame(preview,'front',at),zone_frame(track,'front',at))

    def test_16_bad_steam_metadata_is_a_local_configuration_error(self):
        (self.root/'steamapps').mkdir()
        (self.root/'steamapps/libraryfolders.vdf').write_bytes(b'\xff')
        engine=CS2Profile(Mock(mode='hardware',_lock=RLock()),self.root)
        engine.settings['enabled']=True
        with patch('winreg.OpenKey'),patch('winreg.QueryValueEx',return_value=(str(self.root),1)):
            engine.start()
        self.assertEqual(engine.status,'Configuration Error')
        self.assertIsNone(engine.worker)

    def test_17_failed_unregister_preserves_idle_monitor(self):
        light, activity, callback = Mock(),Mock(),Mock()
        activity.register.side_effect=OSError('busy')
        icon=SimpleNamespace(_idle_lock=Lock(),_idle_closed=False,_hwnd=1,_idle_minutes=45,
                             _idle_requested=callback,_idle_light=light,_mouse_activity=activity)
        icon._configure_mouse_idle=lambda:WindowsTrayIcon._configure_mouse_idle(icon)
        with self.assertRaises(OSError):
            WindowsTrayIcon.set_mouse_idle(icon,None)
        self.assertIs(icon._idle_requested,callback)
        self.assertIs(icon._mouse_activity,activity)
        light.close.assert_not_called()

    def test_18_hardware_dpi_button_capability_matches_safe_driver(self):
        manager=Mock(spec=HardwareManager)
        manager.sync_player=None
        manager.enumerate_devices.return_value=[]
        svc=self.service(mode='hardware',provider=HardwareProvider(manager))
        self.assertIn('dpi',svc.automation.state()['devices']['aerox-3']['controls'])
        svc.automation.save('aerox-3','dpi',{'type':'disabled'})
        self.assertEqual(svc.automation.state()['devices']['aerox-3']['assignments']['dpi'], {'type':'disabled'})
        manager.set_aerox_dpi_button.assert_not_called()  # no action runner in this test

    def test_21_wired_pid_reports_wired_transport(self):
        m=HardwareManager()
        interfaces=[{'vendor_id':0x1038,'product_id':0x183a,'path':b'wired','usage_page':1,'usage':2}]
        with patch.object(m,'_load'),patch('hardware.runtime.hid_interfaces',return_value=interfaces),patch.object(
                m,'_mouse_status',return_value={'battery_percent':65,'charging':True}):
            mouse=next(d for d in m.enumerate_devices() if d['id']=='aerox-3')
        self.assertEqual(mouse['telemetry']['transport'],'wired')

    def test_22_publish_retires_only_obsolete_generated_entries(self):
        path=Path(__file__).resolve().parents[1]/'packaging/install_release.py'
        spec=importlib.util.spec_from_file_location('install_release',path)
        publisher=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(publisher)
        build,dest=self.root/'release',self.root/'installed'
        bundles=Path('_internal/frontend/dist/assets')
        for folder in (build,dest):
            (folder/bundles).mkdir(parents=True)
        (build/'UnifiedPeripheralManager.exe').write_bytes(b'test executable fixture')
        (build/bundles.parent/'index.html').write_text('new')
        (build/bundles/'index-aaaaaaaa.js').write_text('new')
        (dest/bundles/'index-bbbbbbbb.js').write_text('old')
        (dest/bundles/'custom.js').write_text('keep')
        publisher.install(build,dest)
        publisher.install(build,dest)
        self.assertEqual({p.name for p in (dest/bundles).iterdir()},{'index-aaaaaaaa.js','custom.js'})


class InterfaceTests(unittest.TestCase):
    setUp = existing.InterfaceIntegrityTests.setUp
    button = existing.InterfaceIntegrityTests.button
    open_light = existing.InterfaceIntegrityTests.open_light

    def mouse_snapshot(self, settings, battery=lambda:90):
        def snapshot(route):
            response = route.fetch()
            obj = response.json()
            for d in obj['devices']:
                if d['id'] == 'aerox-3':
                    d.update(settings={},desiredSettings=settings,connection='connected',status={'code':'connected'},
                             telemetry={'writeVerification':'acknowledged'},batteryPercent=battery())
                elif d['id'] == 'g733':
                    d.update(settings={},desiredSettings={},connection='disconnected',batteryPercent=None)
            route.fulfill(response=response,json=obj)
        self.page.route('**/snapshot',snapshot)
        self.page.reload()
        self.expect(self.page.locator('.device-card')).to_have_count(3)

    def test_03_first_zone_edit_sends_only_its_color(self):
        self.mouse_snapshot({})
        self.open_light()
        self.page.locator('.color-swatches button').first.click()
        with self.page.expect_request(lambda req:req.method=='PATCH') as sent:
            self.button('Apply').click()
        self.assertEqual(sent.value.post_data_json,{'lightingZones':{'front':'#ff0000'}})

    def test_09_sync_uses_saved_zone_without_general_color(self):
        self.mouse_snapshot({'lightingZones':{'middle':'#12abcd'}})
        self.open_light()
        self.button('Settings').click()
        switch=self.page.get_by_role('switch',name='Sync lights')
        switch.click()
        self.expect(switch).to_be_checked(timeout=2000)
        self.assertEqual(self.server.service.light_sync()['colors'],['#12abcd'])

    def test_19_language_write_failure_can_retry_the_same_language(self):
        requests=[]
        def fail_once(route):
            if route.request.method == 'PUT':
                requests.append(route.request.post_data_json['language'])
                if len(requests)==1:
                    route.fulfill(status=500,json={'error':{'code':'persistence_failed'}})
                    return
            route.continue_()
        self.page.route('**/preferences',fail_once)
        switch=self.page.locator('.language-switch button').first
        switch.click()
        self.expect(self.page.get_by_role('alert')).to_be_visible()
        self.expect(self.page.locator('html')).to_have_attribute('lang','en')
        with self.page.expect_response(lambda response:response.url.endswith('/preferences') and response.request.method=='PUT'):
            switch.click()
        self.assertEqual(self.server.service.preferences()['language'],'tr')
        self.assertEqual(requests,['tr','tr'])

    def test_20_battery_threshold_oscillation_does_not_repeat_alert(self):
        level=[20]
        self.mouse_snapshot({},lambda:level[0])
        alert=self.page.get_by_text('Low battery: SteelSeries Aerox 3 Wireless.',exact=True)
        self.expect(alert).to_have_count(0)  # Native OSD owns battery notifications.
        for percent in (21,20):
            level[0]=percent
            with self.page.expect_response(lambda response: response.url.endswith('/snapshot')):
                self.page.evaluate("window.dispatchEvent(new Event('upm:resume'))")
            if percent==21:
                self.expect(alert).to_have_count(0,timeout=10000)
        # Wait for React to consume the completed second HTTP response.
        self.page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        self.expect(alert).to_have_count(0)

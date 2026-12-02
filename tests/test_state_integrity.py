"""Regression tests using private stores, deterministic scheduling and synthetic transports."""
import json
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from backend.domain import ApiError
from backend.light_sync import DEFAULT
from backend.providers import SimulatedProvider
from backend.service import DeviceService
from hardware import DeviceError, PeripheralAPI
from hardware.runtime import HardwareManager
from hardware.test_runtime import FakeG733
from tests.test_real_integration import SyntheticHardware, SyntheticAutomation


class StateIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.object(DeviceService, '_watch_devices', lambda self: None))

    def service(self, **kw):
        s = DeviceService(self.root, **kw)
        self.stack.callback(s.close)
        return s

    def test_simulation_preserves_hardware(self):
        hw = self.service(mode='hardware', provider=SyntheticHardware())
        hw.update_preferences({'language':'tr'})
        hw.automation.save('aerox-3','dpi',{'type':'disabled'})
        path = self.root/'hardware-settings.json'
        path.write_text('{"aerox-3":{"dpi":1600}}')
        sim = self.service()
        sim.update_preferences({'language':'en'})
        sim.automation.save('aerox-3','dpi',{'type':'default'})
        sim.clear_data()
        self.assertTrue(path.exists())
        reopened = self.service(mode='hardware',provider=SyntheticHardware())
        self.assertEqual(reopened.language(),'tr')
        self.assertEqual(reopened.automation.state()['devices']['aerox-3']['assignments']['dpi']['type'],'disabled')

    def test_stale_profile_rejected_before_writing(self):
        from http.client import HTTPConnection
        from backend.server import create_server
        sv = create_server(data_dir=self.root, token='guard', mode='simulation')
        Thread(target=sv.serve_forever,daemon=True).start()
        self.addCleanup(sv.service.close)
        self.addCleanup(sv.server_close)
        self.addCleanup(sv.shutdown)
        s = sv.service
        a = s.create_profile({'name':'Desk'})
        s.create_profile({'name':'Game'})
        with patch.object(s.provider,'apply', wraps=s.provider.apply) as writer:
            for method, path, body in [('PATCH','devices/aerox-3/settings',{'dpi':1600}),
                                       ('PUT','light-sync',dict(DEFAULT, enabled=True))]:
                connection = HTTPConnection('127.0.0.1', sv.server_port)
                try:
                    connection.request(method,'/api/v1/'+path,json.dumps(body),{
                        'Content-Type':'application/json','X-UPM-Token':'guard','X-UPM-Profile':a['id']})
                    response = connection.getresponse()
                    self.assertEqual(response.status,409)
                    self.assertEqual(json.load(response)['error']['code'],'profile_changed')
                finally:
                    connection.close()
            writer.assert_not_called()

    def test_timeout_is_not_an_acknowledgement(self):
        api = PeripheralAPI(allow_unverified_writes=True)
        for key,value in [('dpi',1600),('polling_rate',500),('top_color','#ff0033'),('rainbow_effect',None)]:
            mouse = Mock()
            getattr(mouse,api._validate(key,value)).return_value = []
            with patch.object(api,'_open',return_value=mouse), self.assertRaises(DeviceError):
                api.set_setting('aerox-3',key,value)

    def test_profile_replaces_zone_exceptions(self):
        s = self.service()
        a = s.create_profile({'name':'A'})
        s.create_profile({'name':'B'})
        s.update('aerox-3',{'lightingZones':{'rear':'#ff0000'}})
        s.activate(a['id'])
        self.assertEqual(s.devices()[2]['settings'],a['settings']['aerox-3'])

    def test_latest_button_assignment_wins(self):
        h = SyntheticHardware()
        s = self.service(provider=h, automation_service=SyntheticAutomation())
        a = s.automation
        a.save('aerox-3','dpi',{'type':'disabled'})
        read, release, newer = Event(),Event(),Event()
        send = a._apply_device
        def gated(*args, **kw):
            if kw.get('wait') is False:
                read.set()
                release.wait(3)
            send(*args, **kw)
        def save():
            a.save('aerox-3','dpi',{'type':'default'})
            newer.set()
        with patch.object(a,'_apply_device',side_effect=gated):
            old = Thread(target=a.reapply,args=('aerox-3',))
            old.start()
            self.assertTrue(read.wait(2))
            new = Thread(target=save)
            new.start()
            newer.wait(.2)
            release.set()
            old.join(3)
            new.join(3)
        self.assertEqual(h.routed[-1][-1],'default')

    def test_failed_assignment_never_supersedes_last_saved_routing(self):
        hardware = SyntheticHardware()
        s = self.service(provider=hardware, automation_service=SyntheticAutomation())
        a = s.automation
        a.save('aerox-3','dpi',{'type':'disabled'})
        with patch('backend.service.os.replace',side_effect=OSError('disk full')), self.assertRaises(ApiError):
            a.save('aerox-3','dpi',{'type':'default'})
        self.assertEqual(hardware.routed[-1][-1],'disabled')
        with patch.object(hardware,'assign_control',side_effect=OSError('offline')), self.assertRaises(ApiError):
            a.save('aerox-3','dpi',{'type':'default'})
        self.assertEqual(json.loads(a._path.read_text())['aerox-3']['dpi']['type'],'disabled')
        a.save('aerox-3','dpi',{'type':'default'})
        self.assertEqual(hardware.routed[-1][-1],'default')

    def player(self, reader):
        m = HardwareManager()
        m._hid = Mock()
        self.stack.enter_context(patch.object(m,'_open',return_value=Mock()))
        self.stack.enter_context(patch('hardware.sync_player.HidppReader',return_value=reader))
        p = m.sync_player
        p.thread = Mock()
        return p

    def enable(self,p):
        p.configure(dict(DEFAULT,enabled=True,effect='static',colors=['#ff0000'],
                         zones={'aerox-3':[],'g733':['top','bottom']}))
        p.tick()

    def test_disconnected_restore_retried(self):
        r = FakeG733()
        original = [v[:4] for v in r.states]
        p = self.player(r)
        self.enable(p)
        with patch.object(p,'headset',side_effect=OSError('offline')):
            p.configure(DEFAULT)
        with patch('hardware.sync_player.time.monotonic',return_value=10**12):
            p.tick()
        self.assertEqual([v[:4] for v in r.states],original)

    def test_interrupted_profile_switch_recovers(self):
        s = self.service(mode='hardware',provider=SimulatedProvider())
        a = s.create_profile({'name':'A'})
        b = s.create_profile({'name':'B'})
        s._profile(b['id'])['settings']['aerox-3']['dpi'] = 1600
        s._save(s._profiles)
        s.activate(a['id'])
        with patch.object(s,'_write_state',side_effect=OSError('interruption')), self.assertRaises(OSError):
            s.activate(b['id'])
        restarted = self.service(mode='hardware',provider=SimulatedProvider())
        current = restarted._profile(restarted.profile_state()['activeProfileId'])
        self.assertEqual(current['settings']['aerox-3']['dpi'],restarted._read_desired()['aerox-3']['dpi'])

    def test_restart_preserves_individual_headset_colors(self):
        r = FakeG733()
        original = [v[:4] for v in r.states]
        for boot in (1,2):
            p = self.player(r)
            if hasattr(p, 'bind_restore_store'):
                p.bind_restore_store(self.root/'headset-restore.json')
            self.enable(p)
            if boot == 2:
                p.configure(DEFAULT)
        self.assertEqual([v[:4] for v in r.states],original)

    def test_idle_rollback_after_disk_failure(self):
        s = self.service()
        timer = Mock()
        s.bind_mouse_idle(timer)
        with patch('backend.service.os.replace',side_effect=OSError('disk full')),self.assertRaises(ApiError):
            s.update_preferences({'mouseLightIdle':True,'mouseIdleMinutes':2})
        timer.assert_called_with(False,30)
        self.assertNotIn('mouseIdleMinutes',s.preferences())

    def test_restore_never_overwrites_new_verified_headset_base(self):
        reader = FakeG733()
        p = self.player(reader)
        self.enable(p)
        with patch.object(p, 'headset', side_effect=OSError('offline')):
            p.configure(DEFAULT)
        with patch('hardware.runtime.HidppReader',return_value=reader):
            p.manager.apply('g733', {'lightingColor':'#0180ff','lightingBrightness':100})
        with patch('hardware.sync_player.time.monotonic',return_value=10**12):
            p.tick()
        self.assertEqual([v[1:4].hex() for v in reader.states], ['0180ff'] * 2)

    def test_simulation_restores_active_profile(self):
        s = self.service()
        s.create_profile({'name':'Desk'})
        s.update('aerox-3',{'dpi':1600})
        self.assertEqual(self.service().devices()[2]['settings']['dpi'],1600)

    def test_multiple_offline_switches_apply_only_latest(self):
        from backend.tests.test_service import RecordingHardware
        hw = RecordingHardware()
        s = self.service(mode='hardware',provider=hw)
        a = s.create_profile({'name':'Desk'})
        s.create_profile({'name':'Game'})
        s.update('g733',{'lightingColor':'#112233'})
        b = s.profile_state()['activeProfileId']
        hw.ready['g733'] = False
        for identity in (a['id'], b, a['id'], b):
            s.activate(identity)
        hw.ready['g733'] = True
        s.restore_settings()
        self.assertEqual(hw.headset['lightingColor'],'#112233')

    def test_commit_survives_failure_after_profile_id_write(self):
        s = self.service(mode='hardware',provider=SimulatedProvider())
        a = s.create_profile({'name':'A'})
        b = s.create_profile({'name':'B'})
        s._profile(b['id'])['settings']['aerox-3']['dpi'] = 1700
        s._save(s._profiles)
        s.activate(a['id'])
        with patch.object(s,'_install_profile_snapshot',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                s.activate(b['id'])
        reopened = self.service(mode='hardware',provider=SimulatedProvider())
        self.assertEqual(reopened.profile_state()['activeProfileId'],b['id'])
        self.assertEqual(reopened._read_desired()['aerox-3']['dpi'],1700)

    def test_late_refresh_preserves_draft(self):
        from backend.server import create_server
        from playwright.sync_api import sync_playwright
        dist = Path(os.environ.get('UPM_TEST_DIST','frontend/dist'))
        if not (dist/'index.html').exists():
            self.skipTest('Build frontend/dist or supply UPM_TEST_DIST')
        sv = create_server(data_dir=self.root,token='t'*40,static_dir=dist,mode='simulation')
        sv.service.update_preferences({'language':'en'})
        Thread(target=sv.serve_forever,daemon=True).start()
        self.addCleanup(sv.service.close)
        self.addCleanup(sv.server_close)
        self.addCleanup(sv.shutdown)
        with sync_playwright() as w:
            browser = w.chromium.launch(channel='msedge',headless=True)
            page = browser.new_page()
            page.goto(f'http://127.0.0.1:{sv.server_port}/#token='+'t'*40)
            page.locator('.device-card',has_text='Aerox').click()
            page.get_by_role('button',name='DPI and mouse settings',exact=True).click()
            dpi = page.get_by_role('slider',name='Mouse sensitivity (DPI)')
            page.evaluate("""() => {let f=window.fetch; window.fetch=async (...a)=>{
                let r=await f(...a); if(String(a[0]).includes('/snapshot')&&!window.held){
                window.held=true; await new Promise(resolve=>window.resumeSnapshot=resolve)}
                return r};window.dispatchEvent(new Event('upm:resume'))}""")
            page.wait_for_function('window.held')
            dpi.press('Home')
            page.evaluate('window.resumeSnapshot()')
            page.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
            self.assertEqual(dpi.input_value(),'100')
            apply = page.get_by_role('button',name='Apply',exact=True)
            self.assertTrue(apply.is_enabled())
            # Switch behind the open draft before the health poll discovers it.
            new_profile = sv.service.create_profile({'name':'Other'})
            apply.click()
            page.get_by_role('alert').filter(has_text='The active profile changed. Review the settings before applying.').wait_for(timeout=5000)
            self.assertEqual(sv.service.profiles()[0]['id'],new_profile['id'])
            self.assertEqual(sv.service.devices()[2]['settings']['dpi'],800)
            browser.close()

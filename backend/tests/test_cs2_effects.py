"""Synthetic GSI only. No physical peripherals or Steam configuration changes."""
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from threading import RLock
from unittest.mock import Mock

from backend import cs2_animation as animation
from backend.cs2 import CS2Profile
from backend.cs2_events import defaults, effective, snapshot, EventPriorityManager, validate
from backend.cs2_gsi import cfg, manage_cfg
from backend.light_sync import DEFAULT, frame_color, plans
from backend.tests.test_cs2 import payload


def round_state(kills=0, hs=0, phase="live", roster=True, mode="competitive"):
    p = payload(kills=kills)
    p["map"]["mode"] = mode
    p["round"]["phase"] = phase
    p["player"]["state"]["round_killhs"] = hs
    if roster:
        p["allplayers"] = {str(123+i): {"team":"CT" if i < 5 else "T",
                            "state":{"health":0 if 5 <= i < kills + 5 else 100}} for i in range(10)}
    return snapshot(p)


class Effects(unittest.TestCase):
    def setUp(self):
        self.profile = defaults()
        self.events = self.profile["events"]
        for event in self.events.values():
            event["enabled"] = True  # Exercise all optional mappings explicitly.
        self.m = EventPriorityManager()

    def feed(self, state, now):
        self.m.feed(state,now,self.events)
        return self.m.select(now,self.events)[0]

    def test_single_kill_headshot_multikills_and_proven_ace(self):
        self.feed(round_state(phase="freezetime"),0)
        for n,key in enumerate(("headshot","double","triple","four","ace"),1):
            self.assertEqual(self.feed(round_state(n,n),n),key)
        self.assertEqual(self.feed(round_state(5,5),9.99),"ace")
        self.assertEqual(self.feed(round_state(5,5),10),"CT")

    def test_five_kills_without_roster_or_in_wrong_mode_never_claim_ace(self):
        for roster,mode in ((False,"competitive"),(True,"deathmatch")):
            self.feed(round_state(phase="freezetime",mode=mode,roster=roster),0)
            self.assertEqual(self.feed(round_state(5,mode=mode,roster=roster),1),"kill")
        self.feed(round_state(phase="freezetime"),3)
        state = round_state(4)
        self.feed(state,4)
        state = round_state(5)
        state["roster"]["T"].popitem()
        self.assertNotEqual(self.feed(state,5),"ace")

    def test_round_and_life_boundaries_clear_pending_kills(self):
        self.feed(round_state(),0)
        self.assertEqual(self.feed(round_state(3),1),"triple")
        state = round_state()
        state.update(number=2)
        self.assertEqual(self.feed(state,1.1),"CT")
        self.assertEqual(self.feed(dict(state,hp=0),1.2),"death")
        self.assertEqual(self.feed(state,1.3),"respawn")

    def test_reported_weapon_player_and_bomb_states(self):
        self.feed(round_state(),0)
        p = payload()
        p["player"]["state"].update(smoked=70,armor=90)
        p["player"]["weapons"] = {"weapon_0":{"type":"Rifle","state":"active","ammo_clip":0}}
        self.assertEqual(self.feed(snapshot(p),1),"empty")
        p["player"]["weapons"]["weapon_0"]["state"]="reloading"
        self.assertEqual(self.feed(snapshot(p),2),"reload")
        p["player"]["state"]["burning"]=5
        self.assertEqual(self.feed(snapshot(p),3),"fire")
        p["player"]["state"].update(armor=50,burning=0)
        self.assertEqual(self.feed(snapshot(p),4),"armor")
        p["bomb"]={"state":"defusing"}
        self.assertEqual(self.feed(snapshot(p),5),"defusing")
        p["player"]["steamid"]="other"
        p.pop("bomb")
        self.assertEqual(self.feed(snapshot(p),6),"spectator")

    def test_wave_phases_and_range(self):
        with tempfile.TemporaryDirectory() as root:
            engine = CS2Profile(Mock(mode="simulation",_lock=RLock()),Path(root))
            self.profile["transitions"]["enabled"] = False
            preview = engine.preview({"profile":self.profile,"event":"ace","device":"aerox-3"})
            effects = plans(dict(DEFAULT,_game={"devices":{"aerox-3":preview}}))["aerox-3"]
            self.assertEqual(len(effects),3)
            start = preview["started"]
            self.assertEqual(len({frame_color(e,start) for e in effects}),3)
            samples = [bytes.fromhex(frame_color(effects[0],start+i/64)[1:]) for i in range(320)]
            for color in animation.RAINBOW:
                self.assertLess(min(max(abs(a-b) for a,b in zip(bytes.fromhex(color[1:]),s)) for s in samples),12)
            self.assertLess(max(max(abs(a-b) for a,b in zip(s,t)) for s,t in zip(samples,samples[1:])),12)
            for e in effects:
                self.assertEqual(frame_color(dict(e,brightness=0),start),"#000000")

    def test_local_overrides_and_keyboard_defaults(self):
        self.profile["overrides"]["aerox-3"]["damage"]={"enabled":False}
        self.assertTrue(effective(self.profile,"g733")["damage"]["enabled"])
        self.assertFalse(effective(self.profile,"aerox-3")["damage"]["enabled"])
        mono = effective(self.profile,"mx-keys-mini")
        self.assertTrue(mono["ace"]["enabled"])
        self.assertFalse(mono["damage"]["enabled"])
        self.assertEqual(mono["four"]["style"],"quadPulse")
        bad = deepcopy(self.profile)
        bad["overrides"]["mx-keys-mini"]["ace"]={"color":"#ff0000"}
        with self.assertRaises(ValueError):
            validate(bad)
        bad = deepcopy(self.profile)
        bad["overrides"]["g733"]["empty"]={"minimum":90,"maximum":30}
        with self.assertRaises(ValueError):
            validate(bad)

    def test_device_priority_flash_level_and_preview_isolation(self):
        with tempfile.TemporaryDirectory() as root:
            target = Mock(mode="hardware",_lock=RLock())
            engine = CS2Profile(target,Path(root))
            engine.selected=True
            engine.settings["events"]["flash"]["enabled"] = True
            engine.settings["overrides"]["g733"]["flash"]={"enabled":False}
            engine.refresh_events()
            for t,n in [(10,200),(11,128)]:
                state = snapshot(payload(flashed=n))
                for d,m in engine.managers.items():
                    m.feed(state,t,engine.by_device[d])
                with engine.condition:
                    engine.render(t)
                tracks=engine.overlay["devices"]
                self.assertNotIn("mx-keys-mini",tracks)
                self.assertEqual(tracks["g733"]["key"],"CT")
                self.assertEqual(tracks["aerox-3"]["started"],engine.clock_offset+10)
                self.assertAlmostEqual(tracks["aerox-3"]["signal"],n/255)
            before=deepcopy(engine.overlay)
            target.reset_mock()
            engine.preview({"device":"mx-keys-mini","event":"exploded","profile":self.profile})
            self.assertEqual(before,engine.overlay)
            target._play_lights.assert_not_called()

    def test_upgrade_only_original_gsi_file(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"test.cfg"
            old,new=cfg("secret",123,legacy=True),cfg("secret",123)
            path.write_bytes(old)
            manage_cfg(path,new,True,old)
            self.assertEqual(path.read_bytes(),new)
            path.write_bytes(old+b"// custom")
            with self.assertRaises(OSError):
                manage_cfg(path,new,True,old)
            self.assertEqual(path.read_bytes(),old+b"// custom")


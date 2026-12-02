"""Clock-driven layered RGB regressions, without a physical device or live game."""
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from pathlib import Path
from threading import RLock
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.cs2 import CS2Profile
from backend import cs2_animation as anim
from backend.cs2_events import defaults, effective, load_profile, V3_EVENTS, TRANSITIONS
from backend.light_sync import ZONES
from backend.tests.test_cs2_effects import round_state
from hardware.runtime import HardwareManager


class Layers(TestCase):
    def setUp(self):
        self.engine = CS2Profile(Mock(mode="hardware",_lock=RLock()),Path(__file__).parent)
        self.engine.selected = True
        self.engine.clock_offset = 0

    def feed(self, now, state):
        with self.engine.condition:
            for device, manager in self.engine.managers.items():
                manager.feed(state,now,self.engine.by_device[device])
            self.engine.render(now)
        return self.engine.overlay["devices"]

    def test_disabled_team_has_no_layer_in_live_or_preview(self):
        self.engine.settings["overrides"]["aerox-3"]["CT"] = {"enabled":False}
        self.engine.refresh_events()
        self.feed(0,round_state())
        live = self.feed(1,round_state(1))["aerox-3"]
        preview = self.engine.preview({"device":"aerox-3","event":"kill","profile":self.engine.settings})
        for track in (live,preview):
            self.assertNotIn("base",track)

    def test_kill_priority_and_ace_protection(self):
        events = self.engine.settings["events"]
        events["headshot"].update(enabled=True,priority=10)
        events["kill"]["priority"] = 99
        events["ace"]["priority"] = 1
        self.engine.refresh_events()
        self.feed(0,round_state(phase="freezetime"))
        self.assertEqual(self.feed(1,round_state(1,1))["aerox-3"]["key"],"kill")
        self.assertEqual(self.feed(2,dict(round_state(5,1,phase="over"),winner="CT"))["aerox-3"]["key"],"ace")
        self.assertEqual(self.feed(3,dict(round_state(5,1,phase="over"),hp=0))["aerox-3"]["key"],"ace")

    def test_stock_mapping_and_keyboard_capability(self):
        profile = defaults()
        self.assertEqual({k for k,v in profile["events"].items() if v["enabled"]},
                         {"T","CT","kill","death","ace","won","lost","matchWon","matchLost"})
        self.assertTrue(all(v["style"] != "solid" for v in profile["events"].values() if v["enabled"]))
        self.assertEqual({k for k,v in effective(profile,"mx-keys-mini").items() if v["enabled"]},
                         {"kill","death","ace","won","matchWon"})
        profile["overrides"]["mx-keys-mini"]["T"] = {"enabled":True}
        self.assertFalse(effective(profile,"mx-keys-mini")["T"]["enabled"])
        self.feed(1,round_state())
        self.assertNotIn("mx-keys-mini",self.feed(2,round_state(1)))

    def test_team_hue_and_phase_cover_every_physical_zone(self):
        self.engine.settings["zones"] = {"aerox-3":["front"],"g733":[]}
        for team,hue in (("CT",anim.BLUE),("T",anim.ORANGE)):
            at = 10 if team == "CT" else 20
            tracks = self.feed(at,dict(round_state(),team=team))
            for d,track in tracks.items():
                self.assertEqual(track["zones"],ZONES[d])
                for n in range(41):
                    t = at + 4 + n/10
                    colors = {anim.zone_frame(track,z,t) for z in ZONES[d]}
                    self.assertEqual(len(colors),1)
                    c = bytes.fromhex(colors.pop()[1:])
                    self.assertTrue(178 <= max(c) <= 255)
                    self.assertEqual(c[0 if team == "CT" else 2],0)
                    self.assertLessEqual(abs(c[1] - (0 if team == "CT" else c[0]*128/255)),1)
                self.assertEqual(anim.zone_frame(track,ZONES[d][0],at+2),hue)
                self.assertEqual(anim.zone_frame(track,ZONES[d][0],at+4),anim.scale(hue,70))

    def test_team_change_and_preemption_start_at_displayed_color(self):
        base = self.feed(10,round_state())["aerox-3"]
        event = self.feed(11,round_state(1))["aerox-3"]
        self.assertEqual(event["key"],"kill")
        self.assertEqual(event["entry"]["seconds"],.25)
        for z in base["zones"]:
            self.assertEqual(anim.zone_frame(event,z,11),anim.zone_frame(base,z,11))
        interrupted = self.feed(11.6,dict(round_state(1),hp=0,team="T"))["aerox-3"]
        self.assertEqual(interrupted["key"],"death")
        self.assertEqual(interrupted["base"]["key"],"T")
        for z in base["zones"]:
            self.assertEqual(anim.zone_frame(interrupted,z,11.6),anim.zone_frame(event,z,11.6))
            self.assertEqual(anim.zone_frame(interrupted,z,13.6),anim.zone_frame(interrupted["base"],z,13.6))
            self.assertEqual(anim.zone_frame(interrupted,z,12,0),"#000000")

    def test_kill_dedup_motion_and_independent_expiry(self):
        base = self.feed(10,dict(round_state(),team="T"))["aerox-3"]
        state = dict(round_state(1),team="T")
        event = self.feed(11,state)["aerox-3"]
        self.assertEqual(event,self.feed(11.1,state)["aerox-3"])
        self.assertEqual(event,self.feed(11.3,dict(round_state(2),team="T"))["aerox-3"])
        self.assertEqual(event["release"],.35)
        for i,z in enumerate(ZONES["aerox-3"]):
            peak = 11 + 1.5*(i*.5+.4)/1.9
            color = bytes.fromhex(anim.zone_frame(event,z,peak)[1:])
            self.assertGreater(color[0],200)
            self.assertEqual(color[1],0)
            self.assertEqual(color[0],color[2])
            self.assertEqual(anim.zone_frame(event,z,13),anim.zone_frame(base,z,13))
        with self.engine.condition:
            self.engine.render(12.5)
        self.assertEqual(self.engine.overlay["devices"]["aerox-3"],base)

    def test_team_switch_during_kill_retains_event_and_new_team_phase(self):
        self.feed(4,round_state())
        event = self.feed(5,round_state(1))["aerox-3"]
        swapped = self.feed(5.6,dict(round_state(1),team="T"))["aerox-3"]
        self.assertEqual((swapped["key"],swapped["started"]),(event["key"],event["started"]))
        self.assertEqual(swapped["base"]["entry"]["seconds"],.4)
        with self.engine.condition:
            self.engine.render(6.5)
        base = self.engine.overlay["devices"]["aerox-3"]
        self.assertEqual((base["key"],base["started"]),("T",5.6))
        for z in base["zones"]:
            self.assertEqual(anim.zone_frame(swapped,z,6.5),anim.zone_frame(base,z,6.5))

    def test_ace_blocks_simultaneous_round_and_later_kills(self):
        self.feed(0,round_state(phase="freezetime"))
        event = self.feed(1,dict(round_state(5,phase="over"),winner="CT"))["g733"]
        self.assertEqual((event["key"],event["duration"]),("ace",5))
        still = self.feed(2,dict(round_state(0,phase="freezetime"),number=2))["g733"]
        self.assertEqual(still["started"],1)
        self.assertEqual(self.feed(3,dict(round_state(1),number=2))["g733"]["key"],"ace")
        self.assertEqual(self.feed(6,dict(round_state(1),number=2))["g733"]["key"],"CT")

    def test_all_event_boundaries_and_regional_fallback(self):
        self.engine.settings["zones"]["aerox-3"] = ["middle"]
        for key in ("kill","death","ace","won","lost","matchWon","matchLost"):
            track = self.engine.preview({"profile":self.engine.settings,"event":key,"device":"aerox-3"})
            start,end = track["started"],track["started"]+track["duration"]
            self.assertEqual(track["base"]["key"],"CT")
            for z in track["zones"]:
                for t in (start,end,end+1):
                    self.assertEqual(anim.zone_frame(track,z,t),anim.zone_frame(track["base"],z,t))
                if z != "middle":
                    self.assertEqual(anim.zone_frame(track,z,start+1),anim.zone_frame(track["base"],z,start+1))

    def test_v3_settings_keep_custom_fields_and_update_stock_values(self):
        old = defaults()
        old.pop("transitions")
        for k,(c,s,d) in V3_EVENTS.items():
            v = old["events"][k]
            v.pop("priority")
            v.update(enabled=True,color=c,style=s,duration=d,minimum=0)
        old["events"]["CT"]["brightness"] = 32
        old["overrides"]["g733"]["flash"] = {"enabled":True}
        migrated = load_profile(deepcopy(old),3)
        self.assertEqual(migrated["transitions"],TRANSITIONS)
        self.assertEqual(migrated["events"]["T"],defaults()["events"]["T"])
        self.assertEqual(migrated["events"]["CT"]["brightness"],32)
        self.assertTrue(effective(migrated,"g733")["flash"]["enabled"])
        self.assertFalse(migrated["events"]["flash"]["enabled"])

    def test_first_mouse_frame_never_seeds_the_white_configuration_default(self):
        manager = HardwareManager()
        player = manager.sync_player
        track = self.feed(10,round_state())["aerox-3"]
        player.plans["aerox-3"] = [{"game":track,"zones":["front"]}]
        manager._writer = Mock()
        manager._writer.color_session.return_value = nullcontext(Mock())
        with patch.object(manager,"_load"), ExitStack() as stack:
            player.open("aerox-3",stack)
            self.assertFalse(player.last_frames)
            manager._mouse_output["front"] = anim.GREEN
            player.open("aerox-3",stack)
            self.assertEqual(player.last_frames["aerox-3"][("front",)][0],anim.GREEN)

    def test_transport_starts_from_last_output_and_enforces_zero(self):
        player = HardwareManager().sync_player
        track = self.feed(10,round_state())["aerox-3"]
        plan = {"game":track,"brightness":100}
        self.assertEqual(player.game_output("aerox-3",("front",),plan,anim.BLUE,anim.GREEN,10),anim.GREEN)
        c = player.game_output("aerox-3",("front",),plan,anim.BLUE,anim.GREEN,10.2)
        self.assertNotIn(c,(anim.BLUE,anim.GREEN))
        self.assertEqual(player.game_output("aerox-3",("front",),dict(plan,brightness=0),"#000000",c,10.25),"#000000")
        player.release("aerox-3")
        self.assertNotIn("aerox-3",player.transitions)

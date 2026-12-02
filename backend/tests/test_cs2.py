"""GSI contracts exercised with local HTTP, fake device delivery and disposable cfg folders."""
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from backend import cs2_gsi as gsi
from backend.cs2 import CS2Profile
from backend.cs2_events import defaults, EventPriorityManager, snapshot, validate
from backend.domain import ApiError
from backend.light_sync import DEFAULT, frame_color, plans
from backend.service import DeviceService


def payload(hp=100, kills=0, flashed=0):
    return {"provider": {"appid": 730, "steamid": "123", "timestamp": 100},
            "player": {"steamid": "123", "activity": "playing", "team": "CT",
                       "state": {"health": hp, "round_kills": kills, "flashed": flashed}},
            "map": {"name": "de_nuke", "round": 1, "phase": "live"}, "round": {"phase": "live"}}


class Events(unittest.TestCase):
    def setUp(self):
        self.events = defaults()["events"]
        for event in self.events.values():
            event["enabled"] = True  # Exercise optional mappings as well as stock effects.
        self.engine = EventPriorityManager()

    def feed(self, p, t):
        self.engine.feed(snapshot(p), t, self.events)
        return self.engine.select(t, self.events)

    def test_simultaneous_edges_deduplicate_and_restore(self):
        self.assertEqual(self.feed(payload(), 0), ("CT", 0))
        hit = payload(20, 1, 180)
        self.assertEqual(self.feed(hit, 1), ("flash", 1))
        self.assertEqual(self.feed(hit, 1.2), ("flash", 1))
        self.assertEqual(self.feed(payload(20, 1), 1.3), ("low", 1))
        self.assertEqual(self.engine.select(1.6, self.events), ("low", 1))
        self.assertEqual(self.engine.select(2.5, self.events), ("low", 1))
        last = payload(0, 1)
        last["round"].update(bomb="exploded", win_team="T")
        self.assertEqual(self.feed(last, 3), ("exploded", 3))
        self.assertEqual(self.feed(last, 4.25), ("exploded", 3))
        self.assertEqual(self.feed(last, 4.6), ("exploded", 3))
        self.assertEqual(self.feed(last, 6), ("CT", 0))

    def test_map_changes_spectating_and_old_packets(self):
        self.feed(payload(), 1)
        p = payload(0, 4, 55)
        p["player"]["steamid"] = "other"
        self.assertEqual(self.feed(p, 2)[0], "spectator")
        p = payload(80, 3)
        p["map"]["round"] = 2
        p["round"]["phase"] = "freezetime"
        self.assertEqual(self.feed(p, 3)[0], "freeze")
        p["provider"]["timestamp"] -= 1
        p["round"]["phase"] = "live"
        self.assertEqual(self.feed(p, 4)[0], "freeze")
        self.assertEqual(self.feed({"provider": p["provider"] | {"timestamp": 110}}, 5)[0], "default")

    def test_bomb_round_team_and_gameover(self):
        p = payload()
        p["player"]["team"] = "T"
        self.assertEqual(self.feed(p, 0)[0], "T")
        p["round"]["bomb"] = "planted"
        self.assertEqual(self.feed(p, 1)[0], "planted")
        p["round"].update(bomb="defused", win_team="T")
        self.assertEqual(self.feed(p, 2)[0], "defused")
        self.events["defused"]["enabled"] = False
        self.assertEqual(self.engine.select(2, self.events)[0], "T")
        p["map"]["phase"] = "gameover"
        self.assertEqual(self.feed(p, 8)[0], "T")

    def test_regions_brightness_and_normal_plan_restoration(self):
        normal = deepcopy(DEFAULT)
        normal["enabled"] = True
        before = plans(normal)
        overlay = dict(defaults()["events"]["death"], style="out", started=10, zones={"g733": [], "aerox-3": ["middle"]})
        effective = plans(dict(normal, _game=overlay))
        self.assertEqual(effective["g733"], before["g733"])
        self.assertNotIn("mx-keys-mini", effective)
        fx = effective["aerox-3"][-1]
        self.assertEqual(fx["zones"], ["middle"])
        for t in (10, 10.4, 12):
            self.assertEqual(frame_color(dict(fx, brightness=0), t), "#000000")
        self.assertEqual(frame_color(fx, 12), "#000000")
        self.assertNotEqual(frame_color(fx, 10.5), "#000000")
        self.assertEqual(plans(normal), before)

    def test_offline_device_retries_latest_game_frame(self):
        from hardware.runtime import HardwareManager
        manager = HardwareManager()
        player = manager.sync_player
        player.thread = Mock()  # Advance ticks deterministically, without a worker.
        game = dict(defaults()["events"]["CT"], started=0, zones={"aerox-3": ["front"], "g733": []})
        sent = Mock()
        with patch.object(player, "open", side_effect=[OSError("offline"), sent]), patch.object(manager, "_load"), patch(
                "hardware.sync_player.time.monotonic", side_effect=[10, 10, 11, 26]):
            player.configure(dict(DEFAULT, _game=game))
            player.tick()
            self.assertEqual(player.delivery["aerox-3"], "retry")
            player.configure(dict(DEFAULT, _game=dict(game, color="#00ff00")))
            player.tick()
            sent.assert_not_called()
            player.tick()
            sent.assert_called_once_with(("front",), "#00ff00")
            self.assertEqual(player.delivery["aerox-3"], "sent")

    def test_invalid_profile_and_nested_types(self):
        for change in ({"duration": float("nan")}, {"brightness": True}, {"color": "<html>"}):
            p = defaults()
            p["events"]["CT"].update(change)
            with self.assertRaises(ValueError):
                validate(p)
        for value in (True, None, []):
            p = payload()
            p["player"]["state"] = value
            with self.assertRaises(ValueError):
                snapshot(p)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "cfg"
        self.folder.mkdir()
        self.svc = DeviceService(self.root)
        self.addCleanup(self.svc.close)
        self.target = Mock(mode="hardware", _closed=False, _lock=threading.RLock(), _save=self.svc._save)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        for p in (patch.object(gsi, "PORT", self.port), patch.object(gsi, "game_dir", return_value=self.folder)):
            p.start()
            self.addCleanup(p.stop)
        self.game = CS2Profile(self.target, self.root)
        self.addCleanup(self.game.close)

    def enable(self, enabled=True, **settings):
        cfg = deepcopy(self.game.settings)
        cfg.update(enabled=enabled, **settings)
        return self.game.save({"profile": cfg, "consent": True})

    def post(self, body, *, raw=False, path="/gsi"):
        host = HTTPConnection("127.0.0.1", self.port, timeout=2)
        if not raw:
            body = json.dumps({"auth": {"token": self.game.token}, **body})
        try:
            host.request("POST", path, body, {"Content-Type": "application/json"})
            response = host.getresponse()
            response.read()
            return response.status
        finally:
            host.close()

    def test_connection_disable_and_manual_profile_switch(self):
        self.assertEqual(self.enable()["status"], "Waiting for CS2")
        self.assertEqual(self.post(payload()), 200)
        self.assertTrue(self.game.live()["active"])
        self.assertEqual(self.game.overlay["key"], "CT")
        self.game.select(False)
        self.post(payload(20))
        self.assertIsNone(self.game.overlay)
        self.game.select(True)
        self.assertIsNotNone(self.game.overlay)
        self.assertEqual(self.enable(False)["status"], "Disabled")
        self.assertFalse((self.folder / gsi.NAME).exists())
        self.assertIsNone(self.game.overlay)
        self.assertIsNone(self.game.worker)
        self.assertIsNone(self.svc.profile_state()["activeProfileId"])

    def test_quiet_listener_finishes_event_without_a_new_packet(self):
        cfg = deepcopy(self.game.settings)
        cfg["events"]["kill"]["duration"] = .3
        cfg["enabled"] = True
        self.game.save({"profile":cfg,"consent":True})
        self.assertEqual(self.post(payload()),200)
        self.assertEqual(self.post(payload(kills=1)),200)
        with self.game.condition:
            self.assertEqual(self.game.overlay["key"],"kill")
            self.assertTrue(self.game.condition.wait_for(lambda:self.game.overlay["key"] == "CT",1.5))

    def test_disconnect_reconnect_and_restart(self):
        self.enable()
        self.post(payload())
        with self.game.condition:
            self.game.last -= 9
            self.assertTrue(self.game.condition.wait_for(lambda: self.game.status == "Disconnected", 2))
        self.assertIsNone(self.game.overlay)
        self.assertEqual(self.post(payload()), 200)
        self.assertTrue(self.game.live()["active"])
        token = self.game.token
        self.game.close()
        restarted = CS2Profile(self.target, self.root)
        self.addCleanup(restarted.close)
        restarted.start()
        self.assertEqual(restarted.status, "Waiting for CS2")
        self.assertEqual(restarted.token, token)
        self.assertIsNone(restarted.overlay)
        self.assertFalse(self.svc.cs2.settings["enabled"])

    def test_bad_json_token_host_data_size(self):
        self.enable()
        self.assertEqual(self.post("!", raw=True), 400)
        self.assertEqual(self.post({"auth": {"token": "wrong"}}), 401)
        self.assertEqual(self.post({"provider": {"appid": 1}}), 400)
        self.assertEqual(self.post("x" * 66000, raw=True), 413)
        self.assertEqual(self.post({}, path="/elsewhere"), 403)
        self.assertEqual(self.game.status, "Waiting for CS2")
        self.assertNotIn(self.game.token, json.dumps(self.game.view()))
        self.assertEqual(self.post(payload()), 200)

    def test_cfg_conflict_preserves_other_files_and_requires_consent(self):
        file = self.folder / gsi.NAME
        foreign = self.folder / "gamestate_integration_other.cfg"
        foreign.write_bytes(b"others")
        with self.assertRaises(ApiError):
            self.game.save({"profile": dict(defaults(), enabled=True), "consent": False})
        self.assertFalse(file.exists())
        file.write_bytes(b"unowned")
        self.assertEqual(self.enable()["status"], "Configuration Error")
        self.assertEqual(file.read_bytes(), b"unowned")
        self.enable(False)
        self.assertEqual(file.read_bytes(), b"unowned")
        self.assertEqual(foreign.read_bytes(), b"others")

    def test_port_conflict_and_disk_failure(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", self.port))
            occupied.listen()
            self.assertEqual(self.enable()["status"], "Port Conflict")
        self.assertFalse((self.folder / gsi.NAME).exists())
        self.enable()
        with patch.object(self.target, "_save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.enable(False)
        self.assertTrue(self.game.settings["enabled"])
        self.assertEqual(self.post(payload()), 200)

    def test_manual_profile_during_game_keeps_new_profile_on_disconnect(self):
        a = self.svc.create_profile({"name": "A"})
        b = self.svc.create_profile({"name": "B"})
        self.svc.activate(a["id"])
        original = self.svc.cs2
        self.svc.cs2 = self.game
        try:
            self.enable()
            self.post(payload())
            self.svc.activate(b["id"])
            self.assertIsNone(self.game.overlay)
            self.post(payload(10))
            self.assertIsNone(self.game.overlay)
            self.enable(False)
            self.assertEqual(self.svc.profile_state()["activeProfileId"], b["id"])
            self.assertEqual(self.svc.light_sync(), DEFAULT)
        finally:
            self.svc.cs2 = original

    def test_stock_colors_are_saturated_and_legacy_custom_colors_survive(self):
        cfg = defaults()
        for key, event in cfg["events"].items():
            rgb = bytes.fromhex(event["color"][1:])
            self.assertEqual(max(rgb), 255)
            self.assertEqual(min(rgb), 255 if event["color"] == "#ffffff" else 0)
        cfg["events"]["default"].update(color="#96a7bb", brightness=35)
        cfg["events"]["CT"]["color"] = "#112233"
        record = {"directory": None, "token": "0" * 64, "profile": cfg}
        self.game.path.write_text(json.dumps(record), encoding="utf8")
        loaded = CS2Profile(self.target, self.root)
        self.assertEqual(loaded.settings["events"]["default"]["color"], "#ffffff")
        self.assertEqual(loaded.settings["events"]["default"]["brightness"], 35)
        self.assertEqual(loaded.settings["events"]["CT"]["color"], "#112233")
        loaded.save({"profile": cfg, "consent": False})
        self.assertEqual(CS2Profile(self.target, self.root).settings, cfg)

    def test_rate_limiter_and_restore_after_quiet_interval(self):
        with gsi.Listener("test", Mock(), port=0) as server, patch("backend.cs2_gsi.time.monotonic") as clock:
            clock.return_value = 10
            self.assertTrue(all(server.allowed() for _ in range(30)))
            self.assertFalse(server.allowed())
            clock.return_value = 11
            self.assertTrue(server.allowed())
            self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_manual_activation_and_mode_isolation(self):
        self.enable(automatic=False)
        self.post(payload())
        self.assertFalse(self.game.live()["active"])
        self.game.select(True)
        self.assertTrue(self.game.live()["active"])
        self.svc.cs2.save({"profile": dict(defaults(), enabled=True), "consent": False})
        self.assertIsNone(self.svc.cs2.worker)
        self.svc.clear_data()
        self.assertTrue((self.folder / gsi.NAME).exists())
        self.assertTrue(self.game.path.exists())


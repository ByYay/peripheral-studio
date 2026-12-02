from copy import deepcopy
from contextlib import contextmanager
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from backend.light_sync import DEFAULT, frame_color, plans, validate
from backend.service import DeviceService
from hardware.runtime import HardwareManager
from hardware.test_runtime import FakeG733


class LightSyncTests(unittest.TestCase):
    def test_palette_endpoints_fade_and_spectrum(self):
        config = dict(DEFAULT, seconds=2, colors=["#ff0000", "#0000ff"], effect="cycle")
        self.assertEqual([frame_color(config, t) for t in (0, 1, 2, 4)],
                         ["#ff0000", "#800080", "#0000ff", "#ff0000"])
        self.assertEqual(frame_color(config, 0.5), "#d70028")
        self.assertEqual(frame_color(dict(config, effect="fade"), 3), "#0000ff")
        self.assertEqual(frame_color(dict(config, effect="fade"), 2), "#060006")
        self.assertEqual(frame_color(dict(config, spectrum=True), 4), "#00ff00")

    def test_breathing_depth_continuity_and_brightness_cap(self):
        config = dict(DEFAULT, effect="fade", colors=["#ffffff"], seconds=2, brightness=40)
        samples = [int(frame_color(config, i / 30)[1:3], 16) for i in range(61)]
        self.assertEqual((min(samples), max(samples)), (5, 102))
        self.assertEqual(samples[:31], sorted(samples[:31]))
        self.assertEqual(samples[30:], list(reversed(samples[:31])))
        self.assertLessEqual(max(abs(b - a) for a, b in zip(samples, samples[1:])), 4)
        for spectrum in (False, True):
            effect = dict(config, colors=["#ff0000", "#0000ff"], spectrum=spectrum)
            for boundary in (0, 2, 4, 12):
                before, after = (bytes.fromhex(frame_color(effect, boundary + dt)[1:]) for dt in (-.001, .001))
                self.assertLessEqual(max(abs(a-b) for a,b in zip(before, after)), 1)
            for i in range(41):
                self.assertEqual(frame_color(dict(effect, brightness=0), i / 20), "#000000")

    def test_frames_follow_transport_time_and_skip_unchanged_zones(self):
        from hardware.sync_player import frame_delay
        with patch("hardware.sync_player.time.monotonic", return_value=10):
            self.assertAlmostEqual(frame_delay(9.99), 1 / 30 - 0.01)
            self.assertAlmostEqual(frame_delay(9.8), 0.015)

        player = HardwareManager().sync_player
        fixed = dict(DEFAULT, effect="cycle", colors=["#123456"], zones=["front"])
        moving = dict(DEFAULT, effect="fade", zones=["rear"])
        player.plans = {"aerox-3": [fixed, moving]}
        send = Mock()
        player.sessions["aerox-3"] = (None, send)
        for t in [10, 10.1, 13]:
            with patch("hardware.sync_player.time.time", return_value=t), patch(
                    "hardware.sync_player.time.monotonic", return_value=t):
                player.tick()
        self.assertEqual([call.args[0] for call in send.call_args_list],
                         [("front",), ("rear",), ("rear",), ("front",), ("rear",)])

    def test_mouse_and_overlay_follow_the_same_deep_fade_at_each_speed(self):
        from hardware.runtime import BREATHING_PERIODS
        m = HardwareManager()
        for speed, seconds in BREATHING_PERIODS.items():
            for brightness in (0, 20, 100):
                settings = dict(lightingColor="#ffffff", lightingBrightness=brightness, lightingSpeed=speed,
                                lightingEffect="breathing", lightingZones={"middle": "#0000ff"})
                for phase in (-1, 0, 0.02, 0.2, 0.5, 0.8, 1):
                    actual = m._aerox_animation_frame(settings, phase * seconds)
                    for zone, color in actual.items():
                        base = settings["lightingZones"].get(zone, settings["lightingColor"])
                        effect = dict(DEFAULT, colors=[base], seconds=seconds, brightness=brightness)
                        self.assertEqual(color, frame_color(effect, phase * seconds))
                    cap = round(255 * brightness / 100)
                    if phase == 0:
                        self.assertEqual(int(actual["front"][1:3], 16), round(255 * brightness * 0.05 / 100))
                    if phase == 0.5:
                        self.assertEqual(int(actual["front"][1:3], 16), cap)

    def test_dark_effect_waits_at_idle_rate_until_it_becomes_visible(self):
        m = HardwareManager()
        player = m.sync_player
        player.plans = {"aerox-3": [dict(DEFAULT, zones=["front"])]}
        send = Mock()
        player.sessions["aerox-3"] = (None, send)
        waits = []

        def wake_after_frame(delay):
            waits.append(delay)
            if len(waits) == 1:
                m._aerox_lighting["lightingBrightness"] = 60
            else:
                player.stop.set()

        m._aerox_lighting["lightingBrightness"] = 0
        with patch.object(player.wake, "wait", side_effect=wake_after_frame), patch(
                "hardware.sync_player.time.monotonic", return_value=10):
            player.run()
        self.assertEqual(waits, [0.25, 1 / 30])
        self.assertEqual(send.call_args_list[0].args, (("front",), "#000000"))

    def test_game_color_tracks_blend_across_keys_and_loop_boundaries(self):
        from backend import cs2_animation as anim
        for style in ("fire", "alternating", "explosion"):
            for zone in range(3):
                frames = anim.clip(style, anim.RED, zone, 3)
                channels = [bytes.fromhex(color[1:]) for color, _ in frames]
                largest_step = max(abs(a-b) for left, right in zip(channels, channels[1:])
                                   for a,b in zip(left, right))
                self.assertLessEqual(largest_step, 36)
                if style != "explosion":
                    self.assertEqual(frames[0], frames[-1])
        for style in ("breathe", "slowBreathe", "fadeInOut"):
            frames = anim.clip(style, anim.RED, 0, 1)
            self.assertEqual([frames[i][1] for i in (0, 32, 64)], [0, 100, 0])

    def test_shared_static_replaces_animation_on_every_zone(self):
        local = dict(effect="fade", spectrum=False, colors=["#abcdef"], seconds=4, zones=["top"])
        config = dict(DEFAULT, enabled=True, effect="static", spectrum=False, colors=["#804020"],
                      brightness=50, local={"g733": [local]})
        shared = plans(validate(config))
        for device, zones in DEFAULT["zones"].items():
            effect, = shared[device]
            self.assertEqual(effect["zones"], zones)
            for moment in (0, 1.5, 6, 22):
                self.assertEqual(frame_color(effect, moment), "#402010")
        self.assertEqual(plans(dict(config, enabled=False))["g733"], [dict(local, phase=0.5)])
        for invalid in (dict(brightness=True), dict(brightness=101), dict(spectrum=True)):
            with self.assertRaises(ValueError):
                validate(dict(config, **invalid))

    def test_reject_invalid_and_persist_per_mode(self):
        for fields in (dict(colors=[]), dict(colors=["bad"]), dict(seconds=True),
                       dict(enabled=True, zones={"aerox-3": [], "g733": []})):
            with self.assertRaises(ValueError):
                validate(dict(DEFAULT, **fields))
        config = dict(DEFAULT, enabled=True, zones={"aerox-3":["front"], "g733":[]})
        with TemporaryDirectory() as directory:
            service = DeviceService(directory)
            service.set_light_sync(config)
            service.close()
            service = DeviceService(directory)
            self.assertEqual(service.light_sync(), config)
            service.clear_data()
            self.assertFalse(service.light_sync()["enabled"])
            service.close()

    def test_local_effects_and_sync_keep_independent_zones(self):
        mouse = dict(effect="cycle", spectrum=False, colors=["#ff0000", "#00ff00"], seconds=4, zones=["front"])
        headset = dict(effect="fade", spectrum=False, colors=["#0000ff"], seconds=6, zones=["top", "bottom"])
        base = dict(DEFAULT, local={"aerox-3": mouse, "g733": headset}, source="aerox-3",
                    zones={"aerox-3": ["front"], "g733": ["top"]})
        self.assertEqual(plans(validate(base))["g733"], [dict(headset, phase=0.5)])
        synchronized = plans(validate(dict(base, enabled=True)))
        self.assertEqual(synchronized["g733"], [dict(mouse, zones=["top"], phase=0),
                                                dict(headset, zones=["bottom"], phase=0.5)])
        self.assertEqual(synchronized["aerox-3"], [dict(mouse, phase=0)])
        self.assertFalse(plans(DEFAULT))
        with self.assertRaises(ValueError):
            validate(dict(base, local={"aerox-3": dict(mouse, zones=["top"])}))

    def test_multiple_palettes_can_be_saved_without_overlapping_zones(self):
        first = dict(effect="cycle", spectrum=False, colors=["#ff0000", "#00ff00"], seconds=4, zones=["front"])
        second = dict(effect="fade", spectrum=False, colors=["#0000ff"], seconds=6, zones=["middle", "rear"])
        config = dict(DEFAULT, local={"aerox-3": [first, second]})
        self.assertEqual(plans(validate(config))["aerox-3"], [dict(first, phase=0), dict(second, phase=0)])
        synced = dict(config, enabled=True, source="aerox-3", zones={"aerox-3": ["rear"], "g733": ["top"]})
        self.assertEqual(plans(validate(synced))["g733"], [dict(first, zones=["top"], phase=0)])
        self.assertEqual(plans(synced)["aerox-3"][-1], dict(second, zones=["middle"], phase=0))
        with self.assertRaises(ValueError):
            validate(dict(config, local={"aerox-3": [first, dict(second, zones=["front"])]}))

    def test_mouse_cycle_travels_between_physical_zones(self):
        for spectrum in (False, True):
            for seconds in (2, 7, 30):
                config = dict(DEFAULT, enabled=True, effect="cycle", spectrum=spectrum,
                              seconds=seconds, brightness=40,
                              zones={"aerox-3": ["rear", "front", "middle"], "g733": ["top", "bottom"]})
                effects = plans(validate(config))
                self.assertEqual(effects["g733"], [dict(config, zones=["top", "bottom"], phase=0)])
                by_zone = {zone: e for e in effects["aerox-3"] for zone in e["zones"]}
                period = seconds * (6 if spectrum else len(config["colors"]))
                times = [0, seconds / 4, period - 0.001, period]
                for t in times:
                    for i, zone in enumerate(("front", "middle", "rear")):
                        effect = by_zone[zone]
                        self.assertEqual(frame_color(effect, t + i * seconds / 2), frame_color(config, t))
                        self.assertEqual(frame_color(dict(effect, brightness=0), t), "#000000")
                        self.assertEqual(frame_color(effect, t), frame_color(effect, t + period))
                self.assertEqual(len({frame_color(e, 0) for e in by_zone.values()}), 3)

    def test_native_mouse_cycle_uses_zone_frames_at_all_brightness_levels(self):
        from hardware.runtime import CYCLE_PERIODS
        manager = HardwareManager()
        manager._writer = Mock()
        for speed, period in CYCLE_PERIODS.items():
            for level in (0, 40, 100):
                settings = dict(lightingEffect="rainbow", lightingSpeed=speed, lightingBrightness=level,
                                lightingColor="#ffffff")
                with patch("hardware.runtime.time.monotonic", return_value=period / 6), patch.object(
                        manager, "_start_breathing") as worker:
                    manager._writer.reset_mock()
                    manager._render_aerox_lighting(settings)
                    calls = [c.args for c in manager._writer.set_setting.call_args_list]
                    cap = round(255 * level / 100)
                    self.assertEqual([c[1] for c in calls], ["top_color", "middle_color", "bottom_color"])
                    self.assertEqual([bytes.fromhex(c[2][1:]) for c in calls],
                                     [bytes((cap, round(255 * fraction * level / 100), 0))
                                      for fraction in (1, 0.5, 0)])
                    self.assertEqual(worker.called, bool(level))

    def test_legacy_palette_and_validation(self):
        from backend.light_sync import load_saved
        for colors in (["#abcDEF"], ["#abcdef", "#ABCDEF"]):
            invalid = dict(DEFAULT, colors=colors, effect="cycle")
            with self.assertRaises(ValueError):
                validate(invalid)
            self.assertEqual(load_saved(invalid)["effect"], "static")

    def test_profile_switch_restores_light_plan(self):
        with TemporaryDirectory() as directory:
            service = DeviceService(directory)
            try:
                first = service.create_profile({"name": "Desk"})
                config = dict(DEFAULT, enabled=True, brightness=27)
                service.set_light_sync(config)
                second = service.create_profile({"name": "Game"})
                service.set_light_sync(dict(DEFAULT, brightness=0))
                service.activate(first["id"])
                self.assertEqual(service.light_sync(), config)
                service.activate(second["id"])
                self.assertFalse(service.light_sync()["enabled"])
                self.assertEqual(service.light_sync()["brightness"], 0)
            finally:
                service.close()

    def test_local_frame_uses_device_brightness(self):
        manager = HardwareManager()
        player = manager.sync_player
        effect = dict(DEFAULT, effect="fade", colors=["#ffffff"], zones=["rear"])
        player.plans = {"aerox-3": [effect]}
        send = Mock()
        player.sessions["aerox-3"] = (None, send)
        with patch("hardware.sync_player.time.time", return_value=3):
            for level, color in [(20, "#333333"), (0, "#000000")]:
                manager._aerox_lighting["lightingBrightness"] = level
                player.tick()
                send.assert_called_with(("rear",), color)

    def test_disabled_sync_worker_exits_and_restarts(self):
        player = HardwareManager().sync_player
        config = dict(DEFAULT, enabled=True, zones={"aerox-3": [], "g733": ["top"]})
        self.addCleanup(player.close)
        with patch.object(player, "tick"):
            for _ in range(2):
                player.configure(config)
                thread = player.thread
                self.assertIsNotNone(thread)
                player.configure(DEFAULT)
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertIsNone(player.thread)

    def test_both_devices_receive_same_color_only_on_selected_zones_and_restore(self):
        manager = HardwareManager()
        manager._hid = Mock()
        reader = FakeG733()
        original = deepcopy(reader.states)
        sent = []
        @contextmanager
        def colors(device):
            yield lambda zone, value: sent.append((zone, value))
        manager._writer = Mock(color_session=colors)
        player = manager.sync_player
        player.thread = Mock()  # drive one frame explicitly
        with patch.object(manager, "_open", return_value=Mock()), patch("hardware.sync_player.HidppReader", return_value=reader):
            player.configure(dict(DEFAULT, enabled=True, seconds=2, effect="cycle", colors=["#ff0000","#0000ff"],
                                  zones={"aerox-3":["middle"], "g733":["top"]}))
            with patch("hardware.sync_player.time.time", return_value=1):
                player.tick()
            self.assertEqual(sent, [("z2", "#800080")])
            from hardware.runtime import G733_ZONES
            i = G733_ZONES["top"]
            self.assertEqual(reader.states[i][1:4], bytes.fromhex("800080"))
            self.assertEqual(original[1-i], reader.states[1-i])
            player.configure(DEFAULT)
            self.assertEqual(reader.states[i][:len(original[i])], original[i])
            self.assertEqual(manager._writer.set_setting.call_count, 1)

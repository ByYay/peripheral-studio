"""Temporary zone overlays. Each device retains its ordinary profile beneath the effect."""
from contextlib import ExitStack
import json
from pathlib import Path
import os
import logging
import threading
import time

from backend import cs2_animation as anim
from backend.light_sync import frame_color, plans
from .hidpp import HidppReader

LOG = logging.getLogger(__name__)
FRAME_INTERVAL = 1 / 30

def frame_delay(started, interval=FRAME_INTERVAL):
    # HID calls already pace writes and wait for acknowledgements. Never catch up in a burst.
    return max(0.015, interval - (time.monotonic() - started))


class SyncPlayer:
    def __init__(self, manager):
        self.manager = manager
        self.config = None
        self.plans = {}
        self.sessions = {}
        self.delivery = {}
        self.last_frames = {}
        self.transitions = {}
        self.headset_base = None
        self.restore_path = None
        self.mouse_path = None
        self.mouse_zones = set()
        self.owned_headset = set()
        self.retry = {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None

    def bind_restore_store(self, path):
        from .runtime import G733_ZONES
        self.restore_path = Path(path)
        self.mouse_path = self.restore_path.with_name("mouse-restore.json")
        if self.mouse_path.exists():
            from backend.light_sync import valid_zones
            zones = json.loads(self.mouse_path.read_text(encoding="utf8"))
            if not valid_zones("aerox-3", zones):
                raise ValueError("Invalid mouse restore record")
            self.mouse_zones = set(zones)
        if self.restore_path.exists():
            record = json.loads(self.restore_path.read_text(encoding="utf8"))
            states = [bytes.fromhex(value) for value in record["states"]]
            zones = set(record["zones"])
            if len(states) != 2 or any(len(s) != 11 for s in states) or not zones <= G733_ZONES.keys():
                raise ValueError("Invalid headset restore record")
            self.headset_base, self.owned_headset = states, zones

    def remember_headset(self, states, zones):
        zones = set(zones)
        if self.restore_path is not None:
            if zones:
                record = {"states": [state.hex() for state in states], "zones": sorted(zones)}
                temporary = self.restore_path.with_suffix(".tmp")
                with temporary.open("w", encoding="utf8") as stream:
                    json.dump(record, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.restore_path)
            else:
                self.restore_path.unlink(missing_ok=True)
        self.headset_base = states if zones else None
        self.owned_headset = zones

    def remember_mouse(self, zones):
        if zones == self.mouse_zones:
            return
        if self.mouse_path is not None:
            if zones:
                temporary = self.mouse_path.with_suffix(".tmp")
                with temporary.open("w", encoding="utf8") as stream:
                    json.dump(sorted(zones), stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.mouse_path)
            else:
                self.mouse_path.unlink(missing_ok=True)
        self.mouse_zones = set(zones)

    def restore_mouse(self):
        from .runtime import AEROX_ZONES
        m = self.manager
        selected = set(self.selected("aerox-3"))
        dropped = self.mouse_zones - selected
        if not dropped or m.aerox_idle_dark:
            return
        m._load()
        lighting = m._aerox_lighting
        animated = lighting.get("lightingEffect") in ("rainbow", "breathing")
        if not selected and animated:
            m._render_aerox_lighting(lighting)
        else:
            colors = m._aerox_animation_frame(lighting,time.monotonic()) if animated else m._aerox_colors(lighting)
            for zone in dropped:
                m._writer.set_setting("aerox-3", AEROX_ZONES[zone][0], colors[zone])
                m._mouse_output[zone] = colors[zone]
        self.remember_mouse(selected)
        self.delivery.pop("aerox-3", None)

    def restore_headset(self):
        from .runtime import G733_ZONES
        dropped = self.owned_headset.difference(self.selected("g733"))
        if not dropped:
            return
        with ExitStack() as stack:
            reader, index, _ = self.headset(stack)
            for name in dropped:
                zone = G733_ZONES[name]
                state = self.headset_base[zone]
                reader.query(index, 0x30, bytes([zone]) + state)
                observed = reader.query(index, 0xE0, bytes([zone]))
                if bytes(observed[1:12]) != state:
                    raise OSError("Headset did not retain restored lighting")
        self.remember_headset(self.headset_base, self.owned_headset - dropped)
        self.delivery.pop("g733", None)

    def selected(self, device):
        return [zone for effect in self.plans.get(device, ()) for zone in effect["zones"]]

    def release(self, device):
        self.last_frames.pop(device, None)
        self.transitions.pop(device, None)
        session = self.sessions.pop(device, None)
        if session:
            session[0].close()

    def configure(self, config):
        m = self.manager
        with m._lock:
            if self.config == config:
                return
            previous_frames = {d:{z:receipt for group,receipt in frames.items() for z in group}
                               for d,frames in self.last_frames.items()}
            old_mouse = set(self.selected("aerox-3"))
            old_headset = set(self.selected("g733"))
            previous_plans = self.plans
            self.config = config
            self.plans = plans(config)
            self.delivery = {device: self.delivery.get(device, "pending") if effects == previous_plans.get(device)
                             else "pending" for device, effects in self.plans.items()}
            mouse = set(self.selected("aerox-3"))
            headset = set(self.selected("g733"))
            self.retry = {device: until for device, until in self.retry.items()
                          if config and config.get("_game") and device in self.plans}
            for device in tuple(self.last_frames):
                if device not in self.plans or not (config and config.get("_game")):
                    self.last_frames.pop(device, None)
            self.wake.set()
            if old_headset != headset:
                self.release("g733")
            if self.owned_headset - headset:
                try:
                    self.restore_headset()
                except (RuntimeError, OSError, ValueError) as exc:
                    self.delivery["g733"] = "retry"
                    self.retry["g733"] = time.monotonic() + 15
                    LOG.warning("Headset lighting restore: %s", exc)
            if old_mouse != mouse:
                self.release("aerox-3")
                if not old_mouse and mouse and m._aerox_lighting.get("lightingEffect") in ("rainbow", "breathing"):
                    m._stop_breathing()
            try:
                self.remember_mouse(self.mouse_zones | old_mouse | mouse)
                self.restore_mouse()
            except (RuntimeError, OSError, ValueError) as exc:
                self.delivery["aerox-3"] = "retry"
                self.retry["aerox-3"] = time.monotonic() + 15
                LOG.warning("Mouse lighting restore: %s", exc)
            if config and config.get("_game"):
                for device, effects in self.plans.items():
                    saved = previous_frames.get(device,{})
                    for e in effects:
                        group = tuple(e["zones"])
                        if e.get("game") and len(group) == 1 and group[0] in saved:
                            self.last_frames.setdefault(device,{})[group] = saved[group[0]]
            if (self.plans or self.owned_headset or self.mouse_zones) and self.thread is None and not self.stop.is_set():
                self.thread = threading.Thread(target=self.run, name="lighting-sync", daemon=True)
                self.thread.start()

    def headset(self, stack):
        from .runtime import G733_HIDPP
        m = self.manager
        handle = m._open(m._load(), G733_HIDPP)
        stack.callback(handle.close)
        reader = HidppReader(handle, 0xff)
        index, zones = m._led_zones(reader)
        if len(zones) != 2:
            raise OSError("Unsupported headset zones")
        return reader, index, zones

    def open(self, device, stack):
        from .runtime import AEROX_ZONES, G733_ZONES, LED_DISABLED, LED_STATIC
        m = self.manager
        m._load()
        if device == "aerox-3":
            send = stack.enter_context(m._writer.color_session(device))
            def send_mouse(selected, color):
                for zone in selected:
                    send(AEROX_ZONES[zone][1], color)
                    m._mouse_output[zone] = color
            if any("tracks" in e.get("game",{}) for e in self.plans.get(device,())):
                for z in AEROX_ZONES:
                    if (color := m._mouse_output.get(z)) is not None:
                        self.last_frames.setdefault(device,{}).setdefault((z,),(color,0))
            return send_mouse
        reader, index, zones = self.headset(stack)
        selected = set(self.selected("g733"))
        added = selected - self.owned_headset
        sampled = any("tracks" in e.get("game",{}) for e in self.plans.get(device,()))
        if sampled or added:
            observed = m._led_states(reader, index, zones)
        if added:
            base = list(self.headset_base or observed)
            for name in added:
                zone = G733_ZONES[name]
                base[zone] = observed[zone]
            self.remember_headset(base, self.owned_headset | added)
        if sampled:
            for name in selected:
                zone = G733_ZONES[name]
                if observed[zone][0] == zones[zone].get(LED_DISABLED):
                    self.last_frames.setdefault(device,{}).setdefault((name,),("#000000",0))
                elif observed[zone][0] == zones[zone].get(LED_STATIC):
                    self.last_frames.setdefault(device,{}).setdefault((name,),("#"+observed[zone][1:4].hex(),0))
        def send_headset(selected, color):
            for name in selected:
                zone = G733_ZONES[name]
                state = bytes([zones[zone][LED_STATIC]]) + bytes.fromhex(color[1:])
                reader.query(index, 0x30, bytes([zone]) + state)
                observed = reader.query(index, 0xE0, bytes([zone]))
                if bytes(observed[1:1+len(state)]) != state:
                    raise OSError("Headset did not retain the synchronized light")
        return send_headset

    def game_output(self, device, zones, effect, color, last, now):
        game = effect.get("game",{})
        if "tracks" not in game:
            return color
        states = self.transitions.setdefault(device,{})
        level = min(effect.get("ceiling",100),effect.get("brightness",100))
        entry = game.get("entry",{})
        stamp = (game["key"],game["started"],entry.get("start"))
        old = states.get(zones)
        if old is None or old[0] != stamp or old[1] != level:
            seconds = game.get("fadeSeconds",0)
            if old and old[1] == level:
                # Scheduled release already ends on the base. Only correct a new ingress.
                end = entry.get("start",0) + entry.get("seconds",0)
                seconds = min(seconds,max(0,end - (now + game["clockOffset"])))
            # Correct the difference from the engine's ingress sample. An on-time
            # transport renders the same transition as the 3D scene.
            origin = color if entry and old and old[1] == level else None
            states[zones] = old = (stamp,level,now,seconds,last,origin)
        _,_,start,seconds,source,origin = old
        if level and source and seconds and now < start + seconds:
            weight = anim.ease((now-start)/seconds)
            if origin:
                target, actual, expected = (bytes.fromhex(c[1:]) for c in (color,source,origin))
                color = "#" + bytes(max(0,min(255,round(t + (a-e)*(1-weight))))
                                     for t,a,e in zip(target,actual,expected)).hex()
            else:
                color = anim.mix(source,color,weight)
        peak = max(bytes.fromhex(color[1:]))
        cap = round(255*level/100)
        return anim.scale(color,cap*100/peak) if peak > cap else color

    def has_mouse_background(self, selected):
        from .runtime import AEROX_ZONES
        lighting = self.manager._aerox_lighting
        return (0 < len(selected) < len(AEROX_ZONES)
                and lighting.get("lightingEffect") in ("rainbow","breathing"))

    def visible_effect(self, device, effect):
        level = effect.get("brightness")
        if level is None:
            level = self.manager.lighting_brightness(device)
        return min(level, effect.get("ceiling", 100)) > 0

    def send_frame(self, device, zones, color, now):
        previous = self.last_frames.setdefault(device, {})
        last, sent_at = previous.get(zones, (None, 0))
        if last != color or now - sent_at >= 3:
            self.sessions[device][1](zones, color)
            previous[zones] = (color, now)

    def tick(self):
        now, monotonic = time.time(), time.monotonic()
        mouse = set(self.selected("aerox-3"))
        if self.mouse_zones != mouse and monotonic >= self.retry.get("aerox-3", 0):
            try:
                self.remember_mouse(self.mouse_zones | mouse)
                self.restore_mouse()
            except (RuntimeError, OSError, ValueError):
                self.delivery["aerox-3"] = "retry"
                self.retry["aerox-3"] = monotonic + 15
        if self.owned_headset - set(self.selected("g733")) and monotonic >= self.retry.get("g733", 0):
            try:
                self.restore_headset()
            except (RuntimeError, OSError, ValueError):
                self.delivery["g733"] = "retry"
                self.retry["g733"] = monotonic + 15
        for device, effects in self.plans.items():
            if (device == 'aerox-3' and self.manager.aerox_idle_dark) or monotonic < self.retry.get(device, 0):
                continue
            try:
                if device not in self.sessions:
                    with ExitStack() as stack:
                        send = self.open(device, stack)
                        self.sessions[device] = (stack.pop_all(), send)
                previous = self.last_frames.setdefault(device, {})
                for effect in effects:
                    zones = tuple(effect["zones"])
                    if "brightness" not in effect:
                        level = self.manager.lighting_brightness(device)
                        effect = {**effect, "brightness": level}
                    offset = effect.get("game", {}).get("clockOffset")
                    sampled_at = time.monotonic() if offset is not None else monotonic
                    color = frame_color(effect, sampled_at + offset if offset is not None else now)
                    last_color = previous.get(zones, (None, 0))[0]
                    color = self.game_output(device,zones,effect,color,last_color,sampled_at)
                    self.send_frame(device,zones,color,sampled_at)
                if device == "aerox-3" and self.has_mouse_background(mouse):
                    background = self.manager._aerox_animation_frame(self.manager._aerox_lighting, monotonic)
                    for zone, color in background.items():
                        if zone not in mouse:
                            self.send_frame(device,(zone,),color,monotonic)
                self.delivery[device] = "sent"
            except (RuntimeError, OSError, ValueError) as exc:
                self.delivery[device] = "retry"
                LOG.debug("Waiting for %s lighting: %s", device, exc)
                self.release(device)
                self.retry[device] = time.monotonic() + 15

    def run(self):
        while not self.stop.is_set():
            started = time.monotonic()
            with self.manager._lock:
                if not self.plans and not self.owned_headset and not self.mouse_zones:
                    self.thread = None
                    return
                try:
                    self.tick()
                except Exception:
                    LOG.exception("Updating synchronized lighting failed")
                moving_mouse = ("aerox-3" in self.sessions and not self.manager.aerox_idle_dark
                                and self.manager.lighting_brightness("aerox-3") > 0
                                and self.has_mouse_background(self.selected("aerox-3")))
                active = moving_mouse or any(
                    effect["effect"] == "fade" or effect["spectrum"] or len(set(effect["colors"])) > 1
                    or bool(effect.get("game", {}).get("base"))
                    or (effect.get("game", {}).get("entry",{}).get("start",0) + effect.get("game",{}).get("fadeSeconds",0)
                        > started + effect.get("game",{}).get("clockOffset",0))
                    or any(len(frames) > 1 for frames in effect.get("game", {}).get("tracks", {}).values())
                    or (effect.get("game", {}).get("style") == "breathe"
                        or effect.get("game", {}).get("style") in ("out", "pulse")
                        and time.time() < effect["game"]["started"] + effect["seconds"])
                    for device in self.sessions
                    if device != "aerox-3" or not self.manager.aerox_idle_dark
                    for effect in self.plans.get(device, ()) if self.visible_effect(device, effect)
                )
            self.wake.wait(frame_delay(started, FRAME_INTERVAL if active else 0.25))
            self.wake.clear()

    def close(self):
        self.stop.set()
        self.wake.set()
        thread = self.thread
        if thread:
            thread.join()
        self.configure(None)

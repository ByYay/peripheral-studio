"""Mode-scoped CS2 profile. The normal device profile remains the restoration target."""
from copy import deepcopy
import json
from pathlib import Path
import secrets
import threading
import time

from . import cs2_gsi as gsi
from .cs2_events import CONTINUOUS, defaults, validate, DEVICES, effective, load_profile, PREVIEW_ONLY, EventPriorityManager
from . import cs2_animation as anim
from .light_sync import ZONES
from .domain import ApiError


class CS2Profile:
    @staticmethod
    def storage_path(directory, mode):
        return directory / f"cs2.{mode}.json"

    def __init__(self, service, directory):
        self.service = service
        self.path = self.storage_path(directory, service.mode)
        self.cleanup_pending = False
        self.settings = defaults()
        self.token = secrets.token_hex(32)
        self.directory = None
        self.error = ""
        self.status = "Disabled"
        self.worker = self.stop = None
        self.lifecycle = threading.RLock()
        self.condition = threading.Condition(service._lock)
        self.revision = 0
        self.overlay = None
        self.last = None
        self.selected = False
        self.managers = {d: EventPriorityManager() for d in DEVICES}
        self.clock_offset = time.time() - time.monotonic()
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf8"))
                token = saved["token"]
                if not isinstance(token, str) or len(token) != 64 or not all(c in "0123456789abcdef" for c in token):
                    raise ValueError()
                directory = saved["directory"]
                if directory is not None and (not isinstance(directory, str) or not Path(directory).is_absolute()):
                    raise ValueError()
                self.settings = load_profile(saved["profile"], saved.get("paletteVersion"))
                self.cleanup_pending = saved.get("cleanupPending") is True and not self.settings["enabled"]
                self.token = token
                self.directory = directory
            except (ValueError, OSError, KeyError, TypeError):
                self.status, self.error = "Configuration Error", "Could not read the saved CS2 profile."

        self.refresh_events()

    def refresh_events(self):
        self.by_device = {d: effective(self.settings,d) for d in DEVICES}

    def live(self, revision=None):
        with self.condition:
            if revision == self.revision and self.status not in ("Disabled", "Configuration Error", "Port Conflict"):
                self.condition.wait_for(lambda: self.revision != revision or self.service._closed, timeout=5)
            return {"status": self.status, "error": self.error, "overlay": deepcopy(self.overlay),
                    "clock": self.clock_offset + time.monotonic(), "revision": self.revision, "active": self.selected and self.last is not None}

    def view(self):
        with self.condition:
            return {**self.live(), "profile": deepcopy(self.settings), "mode": self.service.mode,
                    "defaults": {d: effective(defaults(),d) for d in DEVICES}, "previewOnly": PREVIEW_ONLY,
                    "styles": anim.STYLES, "monoStyles": anim.MONO}

    def changed(self):
        self.revision += 1
        self.condition.notify_all()

    def start(self, *, install=False):
        if self.cleanup_pending:
            self.finish_clear()
            return
        if not self.settings["enabled"] or self.service.mode != "hardware":
            return
        listener = None
        try:
            directory = gsi.game_dir()
            if str(directory) != self.directory:
                raise OSError("Review the CS2 installation and save the profile again.")
            if not install and not (directory / gsi.NAME).is_file():
                raise OSError("The GSI file is missing. Review and save the CS2 profile to create it.")
            try:
                listener = gsi.Listener(self.token, self.receive, gsi.PORT)
            except OSError:
                self.status, self.error = "Port Conflict", "Could not bind the local GSI port."
                return
            gsi.manage_cfg(directory / gsi.NAME, gsi.cfg(self.token, listener.server_port), True,
                           gsi.cfg(self.token, listener.server_port, legacy=True))
            stop = threading.Event()
            self.stop = stop
            self.worker = threading.Thread(target=self.run, args=(listener, stop), name="cs2-gsi", daemon=True)
            self.status, self.error = "Waiting for CS2", ""
            self.worker.start()
            listener = None
        except OSError as exc:
            self.status, self.error = "Configuration Error", str(exc)
        finally:
            if listener is not None:
                listener.server_close()

    def run(self, listener, stop):
        with listener:
            while not stop.is_set():
                listener.expire_peers()
                listener.handle_request()
                with self.condition:
                    if stop.is_set():
                        break
                    now = time.monotonic()
                    if self.last is not None and now - self.last > 8:
                        self.reset("Disconnected")
                    elif self.last is not None and any(end <= now for manager in self.managers.values()
                                                       for _,end in manager.timed.values()):
                        for manager in self.managers.values():
                            manager.timed = {k:v for k,v in manager.timed.items() if v[1] > now}
                        self.render(now)
            listener.expire_peers(closing=True)

    def effect(self, device, key, event, started, state, loop, zones=None):
        style = event["style"]
        # GSI does not give a reliable reload/plant/defuse completion fraction.
        if style == "progress":
            style = "pulse"
        signal = (state.get("flashed") or 0) / 255 if key == "flash" else 1
        speed = event["speed"]
        if style == "bombPulse" and state.get("timer") is not None:
            speed *= 1 + 1 / (1 + state["timer"] / 5)
        if key == "low" and style == "heartbeat":
            speed *= 1 + (25 - min(25,state.get("hp") or 25)) / 50
        pulses = anim.COUNTS.get(style, {"heartbeat":2,"fire":3,"celebration":3,"alternating":2}.get(style,1))
        speed = min(speed, 3 * event["duration"] / pulses)
        zones = self.settings["zones"].get(device, ["white"]) if zones is None else zones
        full = ZONES.get(device, ["white"])
        if key in ("CT", "T"):
            zones = list(full)
        return {**event, "clockOffset":self.clock_offset, "key":key, "started":started, "signal":signal, "speed":speed,
                "loop":loop, "phase":0, "zones":zones, "tracks":{z:anim.clip(style,event["color"],full.index(z),len(full))
                                                    for z in zones}}

    def team_layer(self, device, team, events, started):
        if team and device != "mx-keys-mini" and events[team]["enabled"]:
            return self.effect(device,team,events[team],started,{},True)
        return None

    def preview(self, body):
        if not isinstance(body,dict) or set(body) != {"device","event","profile"}:
            raise ApiError(400,"invalid_body","Invalid CS2 preview.")
        try:
            config = validate(body["profile"])
            device, key = body["device"], body["event"]
            events = effective(config,device)
            event = events[key]
            if device == "mx-keys-mini" and key in ("CT", "T"):
                raise ValueError("No keyboard team lighting")
            now = self.clock_offset + time.monotonic()
            zones = config["zones"].get(device, ["white"])
            track = self.effect(device,key,event,now,{"flashed":255},key in CONTINUOUS,zones)
            settings = config["transitions"]
            if key in ("CT", "T"):
                with self.condition:
                    previous = (self.overlay or {}).get("devices", {}).get(device)
                    seconds = settings["teamMs"] / 1000 if settings["enabled"] else 0
                    self.carry(track, previous, now, seconds)
            elif device != "mx-keys-mini":
                with self.condition:
                    manager = self.managers[device]
                    team = manager.local_team or "CT"
                    started = self.clock_offset + manager.team_started if manager.local_team else now
                base = self.team_layer(device,team,events,started)
                self.compose(track,base,base,now,settings)
            return track
        except (KeyError,ValueError,TypeError) as exc:
            raise ApiError(400,"invalid_body","Invalid CS2 preview.") from exc

    @staticmethod
    def carry(track, previous, now, seconds):
        # Preserve both phase and entry across repeated packets.
        track["fadeSeconds"] = seconds
        same = previous and all(track[k] == previous[k] for k in ("key","started"))
        if same and track["loop"]:
            elapsed = now - track["started"]
            track["phase"] = (previous.get("phase",0) + elapsed * (
                previous["speed"]/previous["duration"] - track["speed"]/track["duration"])) % 1
        if same and all(track[k] == previous[k] for k in (
                "tracks","speed","duration","brightness","minimum","maximum","signal")):
            if "entry" in previous and seconds and previous.get("fadeSeconds") == seconds:
                track["entry"] = previous["entry"]
        else:
            anim.transition(track,previous,now,seconds)
        return track

    def compose(self, track, base, previous, now, settings):
        if base:
            track["base"] = base
            track["zones"] = list(dict.fromkeys(base["zones"] + track["zones"]))
        limit = track["duration"] / 2
        seconds = min(limit, settings["inMs"]/1000) if settings["enabled"] else 0
        track["release"] = min(limit, settings["outMs"]/1000) if settings["enabled"] else 0
        return self.carry(track,previous or base,now,seconds)

    def render(self, now):
        devices = {}
        clock = self.clock_offset + now
        settings = self.settings["transitions"]
        for device, manager in self.managers.items():
            if not self.selected or not self.settings["devices"][device]:
                continue
            if device == "mx-keys-mini" and self.service.mode == "hardware":
                continue
            events = self.by_device[device]
            chosen = manager.select(now,events)
            if not chosen:
                continue
            key, start = chosen
            previous = (self.overlay or {}).get("devices", {}).get(device)
            old_base = (previous.get("base") or (previous if previous["key"] in ("CT","T") else None)) if previous else None
            team = manager.local_team
            base = self.team_layer(device,team,events,self.clock_offset + manager.team_started)
            if base:
                self.carry(base,old_base,clock,settings["teamMs"]/1000 if settings["enabled"] else 0)
            if key == team and base:
                # An expired envelope already ends on the continuously running base.
                if previous and previous["key"] not in ("CT","T") and (previous["loop"] or
                        clock < previous["started"] + previous["duration"] or not previous.get("base")):
                    anim.transition(base,previous,clock,settings["outMs"]/1000 if settings["enabled"] else 0)
                devices[device] = base
            else:
                track = self.effect(device,key,events[key],self.clock_offset+start,manager.previous,key in CONTINUOUS)
                devices[device] = self.compose(track,base,previous,clock,settings)
        overlay = {"devices":devices, "key":next(iter(devices.values()))["key"]} if devices else None
        if self.overlay != overlay:
            self.overlay = overlay
            self.service._play_lights()
            self.changed()

    def receive(self, state):
        with self.condition:
            if self.stop is None or self.stop.is_set():
                return
            now = time.monotonic()
            if self.last is None:
                self.selected = self.settings["automatic"]
                self.status = "Connected"
                self.changed()
            self.last = now
            for device,manager in self.managers.items():
                manager.feed(state,now,self.by_device[device])
                if not self.selected or not self.settings["devices"][device]:
                    manager.timed.clear()
            self.render(now)

    def reset(self, status):
        self.last, self.selected = None, False
        self.managers = {d: EventPriorityManager() for d in DEVICES}
        self.status = status
        self.render(time.monotonic())
        self.changed()

    def select(self, active):
        with self.condition:
            if self.last is not None:
                self.selected = active
                if not active:
                    for manager in self.managers.values():
                        manager.timed.clear()
                self.render(time.monotonic())
                self.changed()

    def stop_worker(self):
        # Never join while holding the service lock needed by the listener.
        if self.stop is not None:
            self.stop.set()
            self.worker.join()
            self.worker = self.stop = None

    def save(self, body):
        if not isinstance(body, dict) or set(body) != {"profile", "consent"} or type(body["consent"]) is not bool:
            raise ApiError(400, "invalid_body", "Invalid CS2 profile request.")
        try:
            config = validate(body["profile"])
        except ValueError as exc:
            raise ApiError(400, "invalid_body", str(exc)) from exc
        with self.lifecycle:
            if self.service._closed:
                raise ApiError(409, "closed", "Application is closing.")
            if self.cleanup_pending:
                self.finish_clear()
                if self.cleanup_pending:
                    raise ApiError(409, "clear_cs2_pending", self.error)
            directory = self.directory
            hardware = self.service.mode == "hardware"
            needs_start = hardware and config["enabled"] and self.worker is None
            if needs_start:
                if not body["consent"]:
                    raise ApiError(409, "cfg_consent", "Confirm creation of the Peripheral Studio GSI file.")
                try:
                    directory = str(gsi.game_dir())
                    if self.directory and self.directory != directory and (Path(self.directory) / gsi.NAME).exists():
                        raise OSError("Disable the integration before changing the CS2 installation.")
                except OSError as exc:
                    with self.condition:
                        self.status, self.error = "Configuration Error", str(exc)
                        self.changed()
                    raise ApiError(409, "cfg_path", str(exc)) from exc
            self.service._save({"profile": config, "token": self.token, "directory": directory, "paletteVersion": 4}, self.path)
            if not config["enabled"]:
                self.stop_worker()
            with self.condition:
                if self.last is not None and config["automatic"] != self.settings["automatic"]:
                    self.selected = config["automatic"]
                self.settings, self.directory = deepcopy(config), directory
                self.refresh_events()
                for device, manager in self.managers.items():
                    events = self.by_device[device]
                    manager.timed = {k:(start,start+events[k]["duration"]) for k,(start,end) in manager.timed.items()
                                     if events[k]["enabled"] and self.settings["devices"][device] and end > time.monotonic()}
                if not config["enabled"]:
                    self.error = ""
                    self.reset("Disabled")
                    if hardware and directory:
                        try:
                            gsi.manage_cfg(Path(directory) / gsi.NAME, gsi.cfg(self.token, gsi.PORT), False,
                                           gsi.cfg(self.token, gsi.PORT, legacy=True))
                        except OSError as exc:
                            self.status, self.error = "Configuration Error", str(exc)
                elif needs_start:
                    self.start(install=True)
                else:
                    self.render(time.monotonic())
                self.changed()
                return self.view()

    def cleanup_record(self):
        return {"profile": defaults(), "token": self.token, "directory": self.directory,
                "paletteVersion": 4, "cleanupPending": True}

    def prepare_clear(self):
        # Called under the service lock after the local transaction commits.
        if self.stop is not None:
            self.stop.set()
        self.settings = defaults()
        self.refresh_events()
        self.cleanup_pending = self.path.exists()
        self.error = ""
        self.reset("Disabled")

    def finish_clear(self):
        self.stop_worker()
        if not self.cleanup_pending:
            return
        try:
            if self.service.mode == "hardware" and self.directory:
                gsi.manage_cfg(Path(self.directory) / gsi.NAME, gsi.cfg(self.token, gsi.PORT), False,
                               gsi.cfg(self.token, gsi.PORT, legacy=True))
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            with self.condition:
                self.status, self.error = "Configuration Error", str(exc)
                self.changed()
            return
        with self.condition:
            self.cleanup_pending = False
            self.directory, self.token = None, secrets.token_hex(32)
            self.status, self.error = "Disabled", ""
            self.changed()

    def close(self):
        with self.lifecycle:
            self.stop_worker()
            with self.condition:
                self.reset("Disabled")


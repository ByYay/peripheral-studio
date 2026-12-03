"""Battery OSD preferences and edge detection from observed telemetry."""
import time
from dataclasses import dataclass

EVENTS = ("charging", "unplugged", "full", "low20", "low10", "critical5")
DEFAULT_OSD = dict.fromkeys(("enabled", *EVENTS), True)
LIMITS = ((20, "low20"), (10, "low10"), (5, "critical5"))


@dataclass(frozen=True)
class BatteryEvent:
    event: str
    name: str
    kind: str
    level: int
    approximate: bool = False


class BatteryEvents:
    def __init__(self, grace_seconds=0, clock=time.monotonic):
        self.previous = {}
        self.grace_seconds = grace_seconds
        self.clock = clock
        self.recent_charge = {}

    def update(self, devices):
        now = self.clock()
        current = {}
        events = []
        for device in devices:
            key = device.get("id")
            telemetry = device.get("telemetry") or {}
            level, charging = device.get("batteryPercent"), telemetry.get("charging")
            if (not key or device.get("connection") != "connected"
                    or (device.get("status") or {}).get("code", "connected") != "connected"
                    or type(level) is not int or not 0 <= level <= 100 or type(charging) is not bool):
                continue
            approx = telemetry.get("batteryMillivolts") is not None
            complete = telemetry.get("chargeComplete")
            old = self.previous.get(key)
            recent = self.recent_charge.get(key)
            transport = telemetry.get("transport")
            # Bridge short USB re-enumerations for charge edges only. Never replay
            # low-battery crossings over missing telemetry or a long sleep.
            if recent and self.grace_seconds and now - recent[0] > self.grace_seconds:
                old = recent = None
            if old is None and recent and recent[1] != charging:
                old = (level, recent[1], set(), recent[2])
            cable_removed = recent and recent[3] == "wired" and transport == "wireless"
            armed = {t for t, _ in LIMITS if level > t} if old is None else set(old[2])
            armed.update(t for t, _ in LIMITS if level > t + 4)
            full_latched = old[3] if old and level >= 96 else False
            event = None
            if old:
                prev_level, was_charging = old[:2]
                finished = complete is True if type(complete) is bool else was_charging and not charging
                if was_charging and not charging and cable_removed:
                    event = "unplugged"
                elif level == 100 and not approx and not full_latched and finished:
                    event = "full"
                elif was_charging != charging:
                    if charging or level < 100 or type(complete) is bool:  # A falling charge flag at 100% can mean charge termination.
                        event = "charging" if charging else "unplugged"
                elif not charging:
                    crossed = [kind for t, kind in LIMITS if t in armed and level <= t < prev_level]
                    if crossed:
                        event = crossed[-1]
            if not charging:
                armed.difference_update(t for t, _ in LIMITS if level <= t)
            if event == "full" or (old is None and level == 100 and (complete is True or not charging)):
                full_latched = True
            if self.grace_seconds:
                self.recent_charge[key] = (now, charging, full_latched, transport)
            current[key] = (level, charging, armed, full_latched)
            if event:
                events.append(BatteryEvent(event, device.get("name") or key, device.get("kind", "mouse"), level, approx))
        self.previous = current
        return events


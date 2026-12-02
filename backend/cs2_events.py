"""Validated local-player GSI snapshots and temporary RGB priorities."""
from copy import deepcopy
import re

from .light_sync import ZONES
from . import cs2_animation as anim

# Duration is the envelope or pulse period in seconds. Field migration uses the previous stock values.
EVENTS = {
    "death": (anim.RED, "out", 1), "ace": (anim.RED, "rainbow", 5),
    "matchWon": (anim.GREEN, "celebration", 5), "matchLost": (anim.RED, "slowBreathe", 5),
    "draw": (anim.YELLOW, "breathe", 3), "flash": (anim.WHITE, "flash", 1),
    "exploded": (anim.RED, "explosion", 2), "defused": (anim.GREEN, "expanding", 2),
    "four": (anim.YELLOW, "fastWave", 2.5), "triple": (anim.MAGENTA, "tripleWave", 2),
    "double": (anim.CYAN, "doubleWave", 1.5), "won": (anim.GREEN, "victory", 2),
    "lost": (anim.RED, "out", 2), "mvp": (anim.YELLOW, "alternating", 3),
    "headshot": (anim.MAGENTA, "doublePulse", 1), "kill": (anim.GREEN, "wave", 0.8),
    "damage": (anim.RED, "doubleFlash", 0.8), "armor": (anim.CYAN, "pulse", 0.5),
    "fire": (anim.RED, "fire", 2), "defusing": (anim.BLUE, "progress", 2),
    "planting": (anim.ORANGE, "progress", 2), "planted": (anim.RED, "bombPulse", 1.4),
    "carry": (anim.YELLOW, "breathe", 2), "low": (anim.RED, "heartbeat", 1.2),
    "reload": (anim.CYAN, "progress", 1), "empty": (anim.RED, "slowPulse", 2),
    "smoke": (anim.WHITE, "dim", 2), "respawn": (anim.GREEN, "pulse", 0.7),
    "roundStart": (anim.WHITE, "pulse", 0.5), "freeze": (anim.YELLOW, "breathe", 2),
    "warmup": (anim.MAGENTA, "breathe", 2), "halftime": (anim.CYAN, "breathe", 2),
    "overtime": (anim.MAGENTA, "breathe", 2), "spectator": (anim.WHITE, "solid", 2),
    "CT": (anim.BLUE, "solid", 2), "T": (anim.ORANGE, "solid", 2),
    "default": (anim.WHITE, "solid", 2),
}
V3_EVENTS = EVENTS.copy()
EVENTS.update({
    "CT": (anim.BLUE, "slowBreathe", 4), "T": (anim.ORANGE, "slowBreathe", 4),
    "kill": (anim.MAGENTA, "smoothWave", 1.5), "death": (anim.RED, "fadeInOut", 2),
    "won": (anim.GREEN, "victory", 3), "lost": (anim.RED, "slowBreathe", 3),
    "matchLost": (anim.RED, "slowFade", 4),
})
PRIORITIES = {"ace":100, "matchWon":90, "matchLost":90, "won":80, "lost":80,
              "death":70, "kill":50, "CT":0, "T":0}
OPTIONAL_PRIORITY = {"flash":85,"exploded":82,"defused":82,"four":65,"triple":64,"double":63,
                     "mvp":62,"headshot":60,"damage":49,"armor":48,"fire":45,"low":35,
                     "reload":31,"empty":30,"smoke":25,"respawn":55,"roundStart":22,
                     "freeze":20,"warmup":20,"spectator":10,"default":0}
KEY_ENABLED = {"kill","death","ace","won","matchWon"}
TRANSITIONS = {"enabled":True,"inMs":250,"outMs":350,"teamMs":400}
DEVICES = (*ZONES, "mx-keys-mini")
KEY_STYLES = {"kill": "pulse", "headshot": "doublePulse", "double": "doublePulse", "triple": "triplePulse",
              "four": "quadPulse", "ace": "celebration", "flash": "flash", "death": "out", "won": "breathe",
              "lost": "out", "matchWon": "celebration", "matchLost": "slowBreathe"}
OPTIONAL_KEYS = {"roundStart": "pulse", "damage": "doubleFlash", "low": "heartbeat", "respawn": "pulse",
                 "fire": "slowPulse", "empty": "pulse", "planting": "slowPulse", "defusing": "slowPulse",
                 "planted": "slowPulse", "defused": "doublePulse", "exploded": "explosion",
                 "mvp": "doublePulse", "draw": "breathe"}
PREVIEW_ONLY = ("halftime", "overtime", "draw")
CONTINUOUS = frozenset(("CT", "T", "default", "flash", "fire", "smoke", "reload", "empty",
                        "carry", "planting", "defusing", "low", "planted", "freeze", "warmup", "spectator"))
KILLS = ("ace", "four", "triple", "double", "headshot", "kill")

# Only upgrade matching stock colors from unversioned profiles.
LEGACY_COLORS = {
    "death": "#ff2020", "exploded": "#ff7610", "defused": "#38de66", "damage": "#ff1818",
    "kill": "#49df65", "low": "#ff2020", "gameover": "#af63ff", "won": "#28da65",
    "lost": "#ef3030", "planted": "#ff2828", "freeze": "#ffce38", "CT": "#3689ff",
    "T": "#ff9126", "default": "#96a7bb",
}


def defaults():
    return {"enabled": False, "automatic": True, "zones": deepcopy(ZONES), "transitions": TRANSITIONS.copy(),
            "devices": dict.fromkeys(DEVICES, True), "overrides": {d: {} for d in DEVICES},
            "events": {key: {"enabled": key in PRIORITIES, "priority": PRIORITIES.get(key, OPTIONAL_PRIORITY.get(key, 40)), "color": color, "style": style, "duration": duration,
                             "brightness": 100, "minimum": 70 if key in ("CT","T") else 0, "maximum": 100, "speed": 1}
                       for key, (color, style, duration) in EVENTS.items()}}


def effective(config, device):
    result = {}
    for key, base in config["events"].items():
        event = base.copy()
        if device == "mx-keys-mini":
            event.update(enabled=key in KEY_ENABLED, style=KEY_STYLES.get(key, OPTIONAL_KEYS.get(key, "solid")),
                         color=anim.WHITE)
        result[key] = {**event, **config["overrides"][device].get(key, {})}
        if device == "mx-keys-mini" and key in ("CT","T"):
            result[key]["enabled"] = False
    return result


def load_profile(profile, version):
    if version == 4:
        return validate(profile)
    if version == 3:
        if not isinstance(profile,dict) or not isinstance(profile.get("events"),dict):
            raise ValueError("Invalid CS2 profile")
        result = defaults()
        for name in ("enabled","automatic","zones","devices","overrides"):
            result[name] = deepcopy(profile[name])
        for key, saved in profile["events"].items():
            if not isinstance(saved,dict):
                raise ValueError("Invalid CS2 event")
            color, style, duration = V3_EVENTS[key]
            previous = {"color":color,"style":style,"duration":duration,"minimum":0,"enabled":True}
            result["events"][key].update({k:v for k,v in saved.items() if v != previous.get(k)})
        return validate(result)
    if not isinstance(profile, dict) or not isinstance(profile.get("events"), dict):
        raise ValueError("Invalid legacy CS2 profile")
    result = defaults()
    for k in ("enabled", "automatic", "zones"):
        result[k] = profile[k]
    # Migrate each field independently so customized brightness, colors and timing survive.
    old_values = {"death": ("#ff0000","out",1.2), "exploded": ("#ff6600","pulse",1.5),
        "defused": ("#00ff00","solid",2), "flash": ("#ffffff","solid",1), "damage": ("#ff0000","out",0.45),
        "kill": ("#00ff00","out",0.8), "low": ("#ff0000","breathe",2), "won": ("#00ff00","pulse",2),
        "lost": ("#ff0000","pulse",2), "planted": ("#ff0000","breathe",1.2), "freeze": ("#ffff00","solid",2),
        "CT": ("#0000ff","solid",2), "T": ("#ff8000","solid",2), "default": ("#0080ff","solid",2)}
    for key, saved in profile["events"].items():
        if key not in result["events"]:
            continue
        state = saved.copy()
        if state.get("enabled") is True:
            state.pop("enabled")
        if key in old_values:
            for name, value in zip(("color", "style", "duration"), old_values[key]):
                if state.get(name) == value or (name == "color" and version is None
                        and str(state.get(name)).lower() == LEGACY_COLORS.get(key)):
                    state.pop(name, None)
        result["events"][key].update(state)
    return validate(result)


def validate(config):
    def require(valid):
        if not valid:
            raise ValueError("Invalid CS2 profile.")
    def valid_event(e, mono=False):
        require(isinstance(e, dict) and set(e) == {"enabled","color","style","duration","brightness","minimum","maximum","speed","priority"})
        require(type(e["enabled"]) is bool and isinstance(e["color"], str) and re.fullmatch("#[0-9A-Fa-f]{6}", e["color"]))
        require(e["style"] in (anim.MONO if mono else anim.STYLES))
        for key, lo, hi in (("duration",0.25,30),("speed",0.25,4),("brightness",0,100),("minimum",0,100),("maximum",0,100)):
            require(type(e[key]) in (int,float) and lo <= e[key] <= hi)
        require(e["minimum"] <= e["maximum"] and type(e["priority"]) is int and 0 <= e["priority"] <= 100)
    require(isinstance(config, dict) and config.keys() == defaults().keys())
    require(all(type(config[k]) is bool for k in ("enabled","automatic")))
    transition = config["transitions"]
    require(isinstance(transition,dict) and transition.keys() == TRANSITIONS.keys() and type(transition["enabled"]) is bool)
    require(all(type(transition[k]) is int and 0 <= transition[k] <= 3000 for k in ("inMs","outMs","teamMs")))
    zones = config["zones"]
    require(isinstance(zones,dict) and zones.keys() == ZONES.keys())
    for d, group in zones.items():
        require(isinstance(group,list) and all(z in ZONES[d] for z in group) and len(group)==len(set(group)))
    for key in ("devices","overrides"):
        require(isinstance(config[key], dict) and set(config[key]) == set(DEVICES))
    require(all(type(v) is bool for v in config["devices"].values()))
    require(isinstance(config["events"], dict) and config["events"].keys() == EVENTS.keys())
    for event in config["events"].values():
        valid_event(event)
    for d, group in config["overrides"].items():
        require(isinstance(group,dict) and group.keys() <= EVENTS.keys())
        for key,e in group.items():
            require(isinstance(e,dict) and (d != "mx-keys-mini" or "color" not in e))
        for e in effective(config,d).values():
            valid_event(e,d == "mx-keys-mini")
    return config


def snapshot(body):
    """Accept sparse snapshots. Never infer a local event from a spectated player."""
    def obj(parent, key):
        value = parent.get(key, {})
        if not isinstance(value, dict):
            raise ValueError("Invalid GSI object")
        return value

    def field(parent, key, kind, low=0, high=2**53):
        value = parent.get(key)
        if value is not None and (type(value) is not kind or
                (kind is int and not low <= value <= high) or
                (kind is str and len(value) > 256)):
            raise ValueError("Invalid GSI field")
        return value

    provider = obj(body, "provider")
    if field(provider, "appid", int) != 730:
        raise ValueError("Not a CS2 snapshot")
    owner = field(provider, "steamid", str)
    player, game, rnd = (obj(body, key) for key in ("player", "map", "round"))
    local = owner and field(player, "steamid", str) == owner
    state = obj(player, "state") if local else {}
    stats = obj(player, "match_stats") if local else {}
    weapons = obj(player, "weapons") if local else {}
    if len(weapons) > 64 or any(not isinstance(w,dict) for w in weapons.values()):
        raise ValueError("Invalid GSI weapons")
    active = next((w for w in weapons.values() if w.get("state") in ("active","reloading")), {})
    bomb = obj(body, "bomb")
    roster = obj(body, "allplayers")
    if len(roster) > 128:
        raise ValueError("Invalid GSI roster")
    teams = {"CT": {}, "T": {}}
    for identity, member in roster.items():
        if not isinstance(member,dict):
            raise ValueError("Invalid roster member")
        team = field(member,"team",str)
        if team in teams:
            teams[team][identity] = field(obj(member,"state"),"health",int,0,100)
    clock = obj(body,"phase_countdowns")
    remaining = clock.get("phase_ends_in")
    try:
        remaining = float(remaining) if isinstance(remaining,(str,int,float)) else None
    except (ValueError, OverflowError):
        remaining = None
    return dict(roster=teams, mode=field(game,"mode",str), bombstate=field(bomb,"state",str),
                timer=remaining if clock.get("phase") == "bomb" and remaining is not None and 0 <= remaining <= 120 else None,
                armor=field(state,"armor",int,0,100), hs=field(state,"round_killhs",int),
                smoked=field(state,"smoked",int,0,255), burning=field(state,"burning",int,0,255),
                reload=active.get("state")=="reloading", clip=field(active,"ammo_clip",int) if active.get("type") in
                ("Pistol","Rifle","SniperRifle","Submachine Gun","Machine Gun","Shotgun","SMG") else None,
                carry=any(w.get("name")=="weapon_c4" for w in weapons.values()),
                mvps=field(stats,"mvps",int), ctWins=field(obj(game,"team_ct"),"matches_won_this_series",int),
                tWins=field(obj(game,"team_t"),"matches_won_this_series",int), owner=owner, observing=bool(field(player,"steamid",str)), local=bool(local), map=field(game, "name", str),
                number=field(game, "round", int), phase=field(game, "phase", str),
                roundphase=field(rnd, "phase", str), bomb=field(rnd, "bomb", str),
                winner=field(rnd, "win_team", str), stamp=field(provider, "timestamp", int),
                team=field(player, "team", str) if local else None,
                activity=field(player, "activity", str) if local else None,
                hp=field(state, "health", int, 0, 100), kills=field(state, "round_kills", int),
                flashed=field(state, "flashed", int, 0, 255))


class EventPriorityManager:
    def __init__(self):
        self.previous = {}
        self.timed = {}
        self.starts = {}
        self.local_team = None
        self.team_started = 0

    def feed(self, state, now, settings):
        old = self.previous
        if (old.get("owner") == state["owner"] and old.get("stamp") is not None
                and state["stamp"] is not None and state["stamp"] < old["stamp"]):
            return
        same_map = bool(state["map"] and old.get("map") == state["map"] and old.get("owner") == state["owner"]
                        and old.get("mode") == state["mode"]
                        and not (old.get("phase") == "gameover" and state["phase"] != "gameover"))
        same = same_map and state["number"] is not None and old.get("number") == state["number"]
        playing = state["activity"] == "playing" and bool(state["map"]) and state["local"]
        respawn = same and playing and old.get("hp") == 0 and (state["hp"] or 0) > 0
        if not same or respawn:
            # Let an already visible round-ending effect finish across the round boundary.
            if not same_map or (respawn and settings["respawn"]["enabled"] and "ace" not in self.timed) or not any(k in ("ace","won","lost","matchWon","matchLost","death") for k in self.timed):
                self.timed.clear()
            self.ace_roster = None
        if not same_map or old.get("number") != state["number"] or respawn:
            self.starts.clear()
        edges = []
        def increased(key):
            return old.get(key) is not None and state[key] is not None and state[key] > old[key]
        def decreased(key):
            return old.get(key) is not None and state[key] is not None and state[key] < old[key]
        team = state["team"]
        if state["local"] and team in ("CT","T") and state["map"]:
            if team != self.local_team or not same_map:
                self.team_started = now
            self.local_team = team
        elif not same_map or state["local"] and team in ("SPECTATOR","Spectator"):
            self.local_team = None
        own_team = getattr(self,"local_team",None)
        enemy = state["roster"]["T" if team == "CT" else "CT"]
        full_roster = (playing and team in ("T","CT") and state["mode"] in ("competitive","premier")
                       and all(len(t) == 5 for t in state["roster"].values())
                       and state["owner"] in state["roster"][team])
        if full_roster and state["roundphase"] == "freezetime" and state["kills"] == 0 and all(h and h > 0 for h in enemy.values()):
            self.ace_roster = dict(enemy)
        elif getattr(self,"ace_roster",None):
            if (not full_roster or self.ace_roster.keys() != enemy.keys()
                    or any(h is None or h > 0 and self.ace_roster[k] == 0 for k,h in enemy.items())):
                self.ace_roster = None
            else:
                self.ace_roster = dict(enemy)
        if same and playing and old.get("activity") == "playing" and old.get("local"):
            if decreased("hp"):
                edges.append("death" if state["hp"] == 0 else "damage")
            if decreased("armor"):
                edges.append("armor")
            if increased("kills"):
                count = state["kills"]
                ace = count == 5 and self.ace_roster and all(h == 0 for h in self.ace_roster.values())
                ranked = (state["phase"] == "live" and state["roundphase"] in ("live","over")
                          and state["mode"] in ("competitive","premier","casual","scrimcomp2v2","wingman"))
                multi = {2:"double",3:"triple",4:"four"}.get(count) if ranked else None
                final_round = old.get("phase") == "live" and state["phase"] == "gameover"
                kill_tier = "ace" if ace and (ranked or final_round) else multi
                candidates = [kill_tier, "headshot" if increased("hs") else None, "kill"]
                edges.extend(k for k in candidates if k and settings[k]["enabled"])
        if respawn:
            edges.append("respawn")
        if same and old.get("roundphase") == "freezetime" and state["roundphase"] == "live":
            edges.append("roundStart")
        if same_map and increased("mvps") and playing and old.get("local"):
            edges.append("mvp")
        terminal = state["bomb"] if state["bomb"] in ("defused","exploded") else state["bombstate"]
        if same and terminal in ("defused","exploded") and terminal not in (old.get("bomb"),old.get("bombstate")):
            edges.append(terminal)
        if same_map and state["winner"] in ("CT","T") and own_team and (not same or old.get("winner") != state["winner"]):
            edges.append("won" if state["winner"] == own_team else "lost")
        if same_map and state["phase"] == "gameover" and own_team:
            wins = [t for t,k in (("CT","ctWins"),("T","tWins")) if increased(k)]
            if len(wins)==1:
                edges.append("matchWon" if wins[0] == own_team else "matchLost")
        # A device owns one timed slot. Lower/equal priority arrivals are discarded.
        active = next((k for k, (_,end) in self.timed.items() if end > now and settings[k]["enabled"]), None)
        arrivals = [k for k in edges if settings[k]["enabled"]]
        if arrivals:
            key = max(arrivals, key=lambda k: (k == "ace", settings[k]["priority"]))
            if active is None or (active != "ace" and (key == "ace" or settings[key]["priority"] > settings[active]["priority"])):
                self.timed = {key: (now, now + settings[key]["duration"])}
        alive = playing and (state["hp"] or 0) > 0
        flags = {"flash": alive and bool(state["flashed"]), "fire": alive and bool(state["burning"]),
                 "smoke": alive and bool(state["smoked"]), "reload": alive and state["reload"],
                 "empty": alive and state["clip"] == 0, "carry": alive and state["carry"],
                 "planting": state["bombstate"] == "planting", "defusing": state["bombstate"] == "defusing",
                 "low": alive and state["hp"] <= 25, "planted": "planted" in (state["bomb"],state["bombstate"]),
                 "freeze": state["roundphase"] == "freezetime", "warmup": state["phase"] == "warmup",
                 "spectator": bool(state["map"] and state["owner"] and not state["local"] and state["observing"]),
                 "CT": playing and team == "CT", "T": playing and team == "T", "default": True}
        self.starts = {k: self.starts.get(k, now) for k, active in flags.items() if active}
        # Once a higher-priority state wins, never replay the suppressed edge later.
        winner = self.select(now,settings)
        if winner and winner[0] not in self.timed:
            self.timed.clear()
        self.previous = state

    def select(self, now, settings):
        candidates = {k:t for k,t in self.starts.items() if k not in ("CT","T") and settings[k]["enabled"]}
        if self.local_team and settings[self.local_team]["enabled"]:
            candidates[self.local_team] = self.team_started
        for k,(start,end) in self.timed.items():
            if settings[k]["enabled"] and now < end:
                candidates[k] = start
        if not candidates:
            return None
        key = max(candidates, key=lambda k:(k == "ace", settings[k]["priority"], k in self.timed,
                                            k == self.local_team, -list(EVENTS).index(k)))
        return key, candidates[key]

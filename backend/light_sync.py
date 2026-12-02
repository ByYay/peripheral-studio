"""Shared clock, palette and zone selection for the mouse and headset."""
from . import cs2_animation
import colorsys
import math
import re

ZONES = {"aerox-3": ["front", "middle", "rear"], "g733": ["top", "bottom"]}
DEFAULT = {"enabled": False, "effect": "fade", "spectrum": False, "colors": ["#00c8ff", "#b050ff"],
           "seconds": 6, "zones": ZONES}


def load_saved(config):
    """Older one-color cycles were visually static."""
    if isinstance(config, dict):
        effects = [config]
        local = config.get("local", {})
        if isinstance(local, dict):
            for group in local.values():
                effects.extend(group if isinstance(group, list) else [group])
        for effect in effects:
            if not isinstance(effect, dict):
                continue
            colors = effect.get("colors")
            if (effect.get("effect") == "cycle" and effect.get("spectrum") is False
                    and isinstance(colors, list) and colors and all(isinstance(c, str) for c in colors)
                    and len({c.lower() for c in colors}) == 1):
                effect.update(effect="static", colors=colors[:1])
    return validate(config)


def validate(config):
    if (not isinstance(config, dict) or not DEFAULT.keys() <= config.keys()
            or config.keys() - DEFAULT.keys() - {"local", "source", "brightness"}):
        raise ValueError("Invalid light sync settings.")
    zones = config["zones"]
    if (type(config["enabled"]) is not bool or not valid_effect(config)
            or type(config.get("brightness", 100)) is not int or not 0 <= config.get("brightness", 100) <= 100
            or not isinstance(zones, dict) or zones.keys() != ZONES.keys()):
        raise ValueError("Invalid light sync settings.")
    for device, selected in zones.items():
        if not valid_zones(device, selected):
            raise ValueError("Invalid lighting zones.")
    if config["enabled"] and not any(zones.values()):
        raise ValueError("Select at least one lighting zone.")
    local = config.get("local", {})
    if not isinstance(local, dict) or not local.keys() <= ZONES.keys():
        raise ValueError("Invalid device lighting effects.")
    for device, saved in local.items():
        effects = saved if isinstance(saved, list) else [saved]
        if len(effects) > len(ZONES[device]):
            raise ValueError("Too many device lighting effects.")
        assigned = set()
        for effect in effects:
            if (not isinstance(effect, dict) or effect.keys() != {"effect", "spectrum", "colors", "seconds", "zones"}
                    or not valid_effect(effect) or not valid_zones(device, effect["zones"])
                    or assigned.intersection(effect["zones"])):
                raise ValueError("Invalid device lighting effect.")
            assigned.update(effect["zones"])
    if "source" in config and config["source"] not in tuple(ZONES):
        raise ValueError("Invalid lighting source.")
    return config


def valid_effect(config):
    colors = config["colors"]
    return (type(config["spectrum"]) is bool and config["effect"] in ("fade", "cycle", "static")
            and (type(config["seconds"]) is int and 2 <= config["seconds"] <= 30
                 or config["effect"] == "cycle" and type(config["seconds"]) in (int, float)
                 and config["seconds"] in (0.5, 1))
            and isinstance(colors, list) and 1 <= len(colors) <= 8
            and (config["effect"] != "static" or (len(colors) == 1 and not config["spectrum"]))
            and all(isinstance(c, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", c) for c in colors)
            and (config["effect"] != "cycle" or config["spectrum"] or len({c.lower() for c in colors}) >= 2))


def valid_zones(device, selected):
    return (isinstance(selected, list) and all(z in ZONES[device] for z in selected)
            and len(set(selected)) == len(selected))


def mouse_cycle_phase(zone):
    # Half a palette step of travel between adjacent physical zones.
    return -0.5 * ZONES["aerox-3"].index(zone)


def plans(config):
    if not config:
        return {}
    local = {device: saved if isinstance(saved, list) else [saved]
             for device, saved in config.get("local", {}).items()}
    source = local.get(config.get("source"), [])
    shared = source[0] if source else {k: v for k, v in config.items() if k != "_game"}
    result = {}
    for device, zones in config["zones"].items():
        synced = zones if config["enabled"] else []
        effects = [{**shared, "zones": synced, "phase": 0}] if synced else []
        for effect in local.get(device, ()):
            independent = [zone for zone in effect["zones"] if zone not in synced]
            if independent:
                effects.append({**effect, "zones": independent, "phase": 0.5 if device == "g733" else 0})
        if device == "aerox-3":
            frames = []
            for effect in effects:
                if effect["effect"] == "cycle" and len(effect["zones"]) > 1:
                    frames.extend({**effect, "zones": [zone], "phase": mouse_cycle_phase(zone)}
                                  for zone in effect["zones"])
                else:
                    frames.append(effect)
            effects = frames
        game = config.get("_game")
        modern = game is not None and "devices" in game
        if modern:
            game = game["devices"].get(device)
        selected = (game["zones"] if modern else game["zones"][device]) if game else []
        if selected:
            effects = [{**e, "zones": keep} for e in effects
                       if (keep := [z for z in e["zones"] if z not in selected])]
            plan = {"effect":"static", "spectrum":False, "colors":[game["color"]], "seconds":game["duration"],
                    "ceiling":config.get("brightness",100) if config["enabled"] else 100}
            if modern:
                for z in selected:
                    effects.append({**plan,"zones":[z],"game":game})
            else:
                effects.append({**plan,"zones":selected,"game":game})
        if effects:
            result[device] = effects
    return result


def breathing_gain(position):
    """Rounded ends and a steady middle limit brightness jumps on slow HID links."""
    ramp = 1 - abs(2 * (position % 1) - 1)
    edge = min(ramp, 1 - ramp)
    corner = 0.16
    distance = edge * edge / (2 * corner) if edge < corner else edge - corner / 2
    rise = distance / (1 - corner)
    return 0.05 + 0.95 * (rise if ramp <= 0.5 else 1 - rise)


def frame_color(config, now):
    if config.get("brightness") == 0 or config.get("ceiling") == 0:
        return "#000000"
    game = config.get("game")
    if game and "tracks" in game:
        return cs2_animation.zone_frame(game,config["zones"][0],now,min(config.get("ceiling",100),config.get("brightness",100)))
    if game:
        position = max(0, now - game["started"]) / game["duration"]
        style = game["style"]
        if style == "out":
            gain = max(0, 1 - position)
        elif style == "pulse":
            gain = math.sin(math.pi * min(position, 1))
        elif style == "breathe":
            gain = breathing_gain(position)
        else:
            gain = 1
        level = min(config.get("ceiling", 100), config.get("brightness", 100)) * game["brightness"] / 10000
        return "#" + bytes(round(c * level * gain) for c in bytes.fromhex(game["color"][1:])).hex()
    position = now / config["seconds"] + config.get("phase", 0)
    fading = config["effect"] == "fade"
    gain = breathing_gain(position) if fading else 1
    # Reach each palette color at the crest, blending through the dimmest point.
    if fading:
        position -= 0.5
    step = math.floor(position)
    fraction = position - step
    if config["spectrum"]:
        hue = (position % 6) / 6
        rgb = [255 * c for c in colorsys.hsv_to_rgb(hue, 1, 1)]
    else:
        colors = config["colors"]
        a = bytes.fromhex(colors[step % len(colors)][1:])
        b = bytes.fromhex(colors[(step + 1) % len(colors)][1:])
        blend = fraction * fraction * (3 - 2 * fraction)
        rgb = [x + (y - x) * blend for x, y in zip(a, b)]
    return "#" + bytes(round(v * gain * config.get("brightness", 100) / 100) for v in rgb).hex()

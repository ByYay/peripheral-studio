"""One sampled animation definition for transport, scene and the hardware-free preview."""
from functools import lru_cache
import math

RED, GREEN, BLUE, ORANGE, YELLOW, CYAN, MAGENTA, WHITE = (
    "#ff0000", "#00ff00", "#0000ff", "#ff8000", "#ffff00", "#00ffff", "#ff00ff", "#ffffff")
RAINBOW = (RED, ORANGE, YELLOW, GREEN, CYAN, BLUE, MAGENTA)
STYLES = ("smoothWave","fadeInOut","slowFade","solid", "pulse", "doublePulse", "triplePulse", "quadPulse", "doubleFlash", "breathe",
          "slowBreathe", "heartbeat", "wave", "doubleWave", "tripleWave", "fastWave", "rainbow",
          "fire", "progress", "bombPulse", "expanding", "explosion", "victory", "alternating",
          "celebration", "out", "flash", "dim", "slowPulse")
MONO = ("solid", "pulse", "doublePulse", "triplePulse", "quadPulse", "doubleFlash", "breathe",
        "slowBreathe", "heartbeat", "celebration", "out", "flash", "slowPulse", "explosion")
SPATIAL = {"wave", "doubleWave", "tripleWave", "fastWave", "rainbow", "expanding", "victory",
           "alternating", "celebration", "progress", "fire"}
COUNTS = {"doublePulse": 2, "doubleFlash": 2, "triplePulse": 3, "quadPulse": 4,
          "doubleWave": 2, "tripleWave": 3, "fastWave": 4}


def ease(x):
    x = min(1, max(0, x))
    return x * x * (3 - 2 * x)


def mix(a, b, weight):
    if a == b or weight <= 0:
        return a
    if weight >= 1:
        return b
    left, right = bytes.fromhex(a[1:]), bytes.fromhex(b[1:])
    return "#" + bytes(round(x + (y - x) * weight) for x, y in zip(left, right)).hex()


def gradient(colors, step):
    index = math.floor(step)
    return mix(colors[index % len(colors)], colors[(index+1) % len(colors)], ease(step-index))


def pulse(x):
    return math.sin(math.pi * (x % 1)) ** 2


@lru_cache(maxsize=256)
def clip(style, color, index, count):
    """Equally spaced samples shared by physical and preview renderers."""
    if style in ("solid", "dim", "flash"):
        return [[color, 25 if style == "dim" else 100]]
    frames = []
    offset = index / max(1, count)
    for i in range(65):
        u = i / 64
        c = color
        if style == "rainbow":
            c = gradient(RAINBOW, u * 7 - index * 2)
            gain = 1
        elif style == "fire":
            c = gradient((color, ORANGE, YELLOW), (u + offset) * 6)
            gain = 0.52 + 0.48 * pulse(u * 3 + offset)
        elif style == "explosion":
            c = (mix(WHITE, ORANGE, ease((u - 0.04) / 0.20)) if u < 0.24
                 else mix(ORANGE, color, ease((u - 0.24) / 0.32)))
            gain = min(1, u * 32, (1 - u) / 0.6) if color != WHITE else 1 - u
        elif style == "doubleFlash":
            phase = (u * 2) % 1
            gain = max(0, 1 - abs(phase - 0.25) * 4)
        elif style == "smoothWave":
            center = -0.4 + u * 1.9
            gain = 0.18 + 0.82 * math.exp(-((index / max(1, count-1) - center) / 0.44) ** 2)
        elif style == "fadeInOut":
            gain = pulse(u)
        elif style == "slowFade":
            gain = 1 - ease(u)
        elif style == "out":
            gain = 1 - u
        elif style == "heartbeat":
            gain = max(pulse(u / 0.18) if u < 0.18 else 0,
                       0.75 * pulse((u - 0.24) / 0.2) if 0.24 <= u < 0.44 else 0)
        elif style in ("breathe", "slowBreathe"):
            gain = pulse(u)
        elif style in SPATIAL:
            pos = u * COUNTS.get(style, 1) - offset
            if style == "expanding":
                gain = max(0, 1 - abs(u * 1.6 - offset) * 2)
            elif style == "victory":
                gain = min(1, max(0, u * 4 - offset * 2)) * (1 - 0.3 * u)
            else:
                gain = pulse(pos)
            if style == "alternating":
                c = gradient((color, WHITE), (u + offset) * 4)
            elif style == "celebration":
                c = gradient((color, YELLOW, WHITE), (u - offset) * 3)
        else:
            gain = pulse(u * COUNTS.get(style, 1))
        frames.append([c, round(100 * gain)])
    return frames


def sample(frames, position):
    x = min(1, max(0, position)) * (len(frames) - 1)
    i = int(x)
    color, a = frames[i]
    next_color, b = frames[min(i + 1, len(frames) - 1)]
    return mix(color, next_color, x-i), (a + (b - a) * (x - i)) / 100


def raw_frame(effect, frames, now, brightness):
    elapsed = max(0, now - effect["started"])
    u = elapsed * effect["speed"] / effect["duration"] + effect.get("phase", 0)
    if not effect["loop"] and effect["style"] in ("out","explosion","slowFade","smoothWave","fadeInOut","victory"):
        u = min(1, elapsed / effect["duration"]) ** (1 / effect["speed"])
    elif effect["loop"] or effect["speed"] > 1 and elapsed < effect["duration"]:
        u %= 1
    color, gain = sample(frames, u)
    gain = (effect["minimum"] + (effect["maximum"] - effect["minimum"]) * gain) / 100
    gain *= effect["signal"] * effect["brightness"] * brightness / 10000
    return "#" + bytes(round(c * gain) for c in bytes.fromhex(color[1:])).hex()



def zone_frame(track, zone, now, brightness=100):
    """Evaluate the current base and event at the same instant, even between GSI packets."""
    base = track.get("base")
    background = zone_frame(base, zone, now, brightness) if base else None
    frames = track["tracks"].get(zone)
    color = raw_frame(track, frames, now, brightness) if frames else background
    if color is None:
        return "#000000"
    release = track.get("release", 0)
    if background and not track["loop"]:
        remaining = track["started"] + track["duration"] - now
        if remaining <= 0:
            color = background
        elif release:
            color = mix(background, color, ease(remaining / release))
    entry = track.get("entry")
    if entry and zone in entry["from"]:
        origin = scale(entry["from"][zone], brightness)
        color = mix(origin, color, ease((now - entry["start"]) / entry["seconds"]))
    return color


def scale(color, percent):
    return "#" + bytes(round(c * percent / 100) for c in bytes.fromhex(color[1:])).hex()


def transition(track, previous, now, seconds):
    if previous and seconds > 0:
        colors = {z: zone_frame(previous, z, now) for z in track["zones"] if z in previous["zones"]}
        track["entry"] = {"start":now, "seconds":seconds, "from":colors}
    return track

"""Select connected devices for the low-battery taskbar strip."""

DEVICE_IDS = {"aerox-3", "g733", "mx-keys-mini"}


def low_batteries(devices, *, simulation=False):
    connection = "simulated" if simulation else "connected"
    result = {}
    for device in devices:
        key, level = device.get("id"), device.get("batteryPercent")
        if (key in DEVICE_IDS and device.get("connection") == connection
                and (device.get("status") or {}).get("code", connection) == connection
                and type(level) is int and 0 <= level < 20):
            name = str(device.get("name") or key)
            result[key] = (f"Demo Â· {name}" if simulation else name, level)
    return result

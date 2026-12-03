"""Peripheral MVP API. Upstream support is not physical-device verification.

Sources: https://flozz.github.io/rivalcfg/devices/aerox3_wireless.html
https://github.com/Sapd/HeadsetControl
https://pwr-solaar.github.io/Solaar/
"""
from contextlib import contextmanager
import importlib
import os
import re
import threading
from datetime import datetime, timezone


# Only the DPI button is managed: native DPI cycling, disabled, or F23 for an app action.
AEROX_PRODUCTS = (0x1838, 0x183A, 0x1878, 0x187A)
AEROX_WIRED = (0x183A, 0x187A)  # rivalcfg aerox3_wireless_wired: the mouse connected by its cable
DPI_BUTTON_MAPPINGS = {'dpi': 'buttons(button6=dpi)', 'disabled': 'buttons(button6=disabled)',
                       'action': 'buttons(button6=F23)'}


# The Windows HID backend uses shared discovery state, including inside rivalcfg.get_mouse.
_discovery_lock = threading.RLock()
# Reader and writer instances use the same physical command/response endpoint.
_aerox_io_lock = threading.RLock()


def hid_interfaces(hid, *ids):
    with _discovery_lock:
        return hid.enumerate(*ids)


class DeviceError(RuntimeError):
    pass


class PeripheralAPI:
    """JSON-compatible synchronous API; call off the UI thread.

    settings writes are transport acknowledgements, not hardware readback.
    No network listener, arbitrary commands, or persistent firmware writes.
    """

    def __init__(self, *, allow_unverified_writes=False):
        self.allow_unverified_writes = allow_unverified_writes
        self._lock = _aerox_io_lock

    def catalog(self):
        """Capabilities of this low-level writer. HardwareManager discovers the full desktop feature set."""
        return [
            {"id": "aerox-3", "backend": "rivalcfg", "verification": "upstream-only",
             "settings": ["dpi", "polling_rate", "top_color", "middle_color",
                          "bottom_color", "sleep_timer", "dim_timer"], "battery": True},
            {"id": "g733", "backend": "headsetcontrol", "verification": "blocked",
             "settings": [], "battery": False,
             "reason": "Use HardwareManager for G733 HID++ telemetry and lighting."},
            {"id": "mx-keys-mini", "backend": "hid++", "verification": "blocked",
             "settings": [], "battery": False,
             "reason": "Use HardwareManager for keyboard HID++ discovery and backlight."},
        ]

    def _open(self, device_id):
        if device_id != "aerox-3":
            raise DeviceError("unsupported_backend")
        if any(k.startswith("RIVALCFG_") for k in os.environ):
            raise DeviceError("rivalcfg_environment_override_not_allowed")
        try:
            hid = importlib.import_module("hid")
            mouse = importlib.import_module("rivalcfg.mouse")
        except ImportError as exc:
            raise DeviceError("missing_dependency: rivalcfg") from exc
        with _discovery_lock:
            candidates = {d["product_id"] for d in hid_interfaces(hid, 0x1038)
                          if d["product_id"] in (0x1838, 0x183A, 0x1878, 0x187A)}
            # Each transport exposes several HID interfaces. Prefer the cable when present.
            candidates = candidates.intersection(AEROX_WIRED) or candidates
            if len(candidates) != 1:
                raise DeviceError("device_missing_or_ambiguous")
            return mouse.get_mouse(vendor_id=0x1038, product_id=candidates.pop())

    def status(self, device_id):
        with self._lock:
            mouse = self._open(device_id)
            try:
                battery = mouse.battery
                level = battery.get("level")
                if level is not None and (type(level) is not int or not 0 <= level <= 100):
                    raise DeviceError("invalid_battery_response")
                return {"id": device_id, "battery_percent": level,
                        "charging": battery.get("is_charging"),
                        "observed_at": datetime.now(timezone.utc).isoformat(),
                        "source": "hardware", "settings_readback": False}
            finally:
                mouse.close()

    def set_setting(self, device_id, setting, value=None):
        paired = setting == "dpi_pair"
        method = self._validate("dpi" if paired else setting, value)
        if not self.allow_unverified_writes:
            raise DeviceError("hardware_writes_disabled_pending_verification")
        # Aerox exposes a write-only full map. The vendor encoder resets every
        # omitted button, so a single-button edit cannot use that command.
        if setting == "buttons_mapping":
            raise DeviceError("Cannot safely read or change a single Aerox button mapping.")
        with self._lock:
            mouse = self._open(device_id)
            try:
                if setting in ("dpi", "dpi_pair"):
                    # The waking receiver may return an idle marker or a stale reply.
                    # Resending this absolute preset table is idempotent and uses the normal HID delay.
                    for _ in range(3):
                        reply = getattr(mouse, method)([value, value] if paired else value)
                        if reply is None or (reply and reply[0] == 0x6d):
                            break
                    else:
                        raise DeviceError("Mouse did not acknowledge the command")
                else:
                    reply = getattr(mouse, method)() if setting == "rainbow_effect" else getattr(mouse, method)(value)
                    if reply is not None and not reply:
                        raise DeviceError("Mouse did not acknowledge the command")
                return {"id": device_id, "setting": setting, "requested": value,
                        "status": "sent" if reply is None else "acknowledged", "readback_verified": False}
            finally:
                mouse.close()

    @contextmanager
    def color_session(self, device_id):
        """Keep the mouse open for frequent zone color updates (software effects).

        Yields set(zone, color) with zone in z1/z2/z3; each call is validated.
        """
        if not self.allow_unverified_writes:
            raise DeviceError("hardware_writes_disabled_pending_verification")
        with self._lock:
            mouse = self._open(device_id)
        def set_color(zone, color):
            self._validate("top_color", color)
            if zone not in ("z1", "z2", "z3"):
                raise ValueError("unknown zone")
            with self._lock:
                reply = getattr(mouse, f"set_{zone}_color")(color)
                if reply is not None and not reply:  # receiver timed out; wired commands return None
                    raise DeviceError("Mouse did not acknowledge the lighting command")
        try:
            yield set_color
        finally:
            with self._lock:
                mouse.close()

    @staticmethod
    def _validate(setting, value):
        ranges = {"dpi": (100, 18000), "sleep_timer": (0, 20), "dim_timer": (0, 1200)}
        if setting in ranges:
            low, high = ranges[setting]
            if type(value) is not int or not low <= value <= high:
                raise ValueError("integer out of range")
            if setting == 'dpi' and value % 100:
                raise ValueError('DPI must be a multiple of 100')
        elif setting == "polling_rate":
            if type(value) is not int or value not in (125, 250, 500, 1000):
                raise ValueError("invalid polling rate")
        elif setting in ("top_color", "middle_color", "bottom_color"):
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError("expected #RRGGBB")
        elif setting == "rainbow_effect":
            if value is not None:
                raise ValueError("rainbow effect takes no value")
        elif setting == "buttons_mapping":
            if value not in DPI_BUTTON_MAPPINGS.values():
                raise ValueError("unsupported button mapping")
        else:
            raise DeviceError("unsupported_setting")
        return "set_" + {"dpi": "sensitivity", "top_color": "z1_color",
                         "middle_color": "z2_color", "bottom_color": "z3_color"}.get(setting, setting)

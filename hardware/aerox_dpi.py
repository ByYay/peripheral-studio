"""Aerox CPI input reports. No button-map command is used."""
import threading
from datetime import datetime, timezone

from . import AEROX_PRODUCTS, AEROX_WIRED, DeviceError, hid_interfaces


class AeroxDpi:
    def __init__(self, manager):
        self.manager = manager
        self.target = None
        self.mode = "dpi"
        self.path = self.stop = self.observed = self.active = None

    def detach(self):
        if self.stop is not None:
            self.stop.set()
        self.stop = self.path = self.observed = self.active = None

    def attach(self, interfaces):
        ports = [d for d in interfaces if d["vendor_id"] == 0x1038 and d["product_id"] in AEROX_PRODUCTS]
        wired = any(d["product_id"] in AEROX_WIRED for d in ports)
        paths = {d["path"] for d in ports if d.get("usage_page") == 0xffc1
                 and (d["product_id"] in AEROX_WIRED) == wired}
        path = next(iter(paths)) if len(paths) == 1 else None
        if path == self.path:
            return
        self.detach()
        if path is None:
            return
        from rivalcfg.devices.dpi.truemove_air import choices
        decoded = {code: dpi for dpi, code in choices.items()}
        handle = self.manager._load().device()
        try:
            handle.open_path(path)
        except (OSError, ValueError):
            handle.close()
            return
        stop = threading.Event()
        self.path, self.stop = path, stop
        threading.Thread(target=self.listen, args=(handle, stop, decoded), name="aerox-cpi", daemon=True).start()

    def listen(self, handle, stop, decoded):
        try:
            while not stop.is_set():
                packet = handle.read(64, 250)
                if packet:
                    with self.manager._lock:
                        pressed = self.stop is stop and self.consume(packet, decoded)
                    if pressed and not stop.is_set():
                        self.manager._report("aerox-3", "dpi")
        except (OSError, ValueError):
            pass
        finally:
            handle.close()
            with self.manager._lock:
                if self.stop is stop:
                    self.detach()
                    self.manager._cache = None

    def consume(self, packet, decoded):
        if packet and packet[0] == 0:
            packet = packet[1:]
        if len(packet) < 4 or packet[0] != 0xad:
            return False
        count, index = packet[1:3]
        if not 1 <= count <= 5 or index >= count or len(packet) < 3 + count:
            return False
        slots = [decoded.get(b) for b in packet[3:3 + count]]
        if None in slots:
            return False
        previous = self.active
        ours = slots == [self.target, self.target]
        self.active = index if ours else None
        self.observed = (slots[index], datetime.now(timezone.utc).isoformat(), slots)
        self.manager._cache = None
        return self.mode == "action" and ours and previous is not None and previous != index

    def write(self, dpi, mode):
        # Keep sensor sensitivity identical while the native CPI button toggles the index.
        setting = "dpi_pair" if mode == "action" else "dpi"
        receipt = self.manager._writer.set_setting("aerox-3", setting, dpi)
        self.observed = None
        self.target, self.mode = dpi, mode
        self.active = 0 if mode == "action" else None
        return receipt

    def set_mode(self, mode):
        if mode not in ("dpi", "disabled", "action"):
            raise ValueError("unsupported DPI button mode")
        dpi = self.target or (self.observed[0] if self.observed else None)
        if dpi is None:
            if mode == "dpi":
                self.mode = mode
                return
            raise DeviceError("Apply the mouse DPI setting before assigning the DPI button.")
        if mode == "action":
            self.attach(hid_interfaces(self.manager._load(), 0x1038))
            if self.path is None:
                raise DeviceError("Aerox CPI notification interface unavailable.")
        self.write(dpi, mode)

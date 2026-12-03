"""Nonactivating battery overlay. All HWND operations run on the tray message loop."""
import ctypes as c
from ctypes import wintypes as wt
from collections import deque
from functools import lru_cache
import os
from pathlib import Path
from threading import Lock
import time

from PIL import Image, ImageDraw, ImageFont
from backend.battery_events import DEFAULT_OSD
from .taskbar_battery import H, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT, paint_layer, user

OSD_TIMER = 0x4B2
WM_OSD = 0x8018
LABELS = {
    "charging": ("Charging", "Şarj oluyor", "#53adff"),
    "unplugged": ("Charger disconnected", "Şarj bağlantısı kesildi", "#d2d8df"),
    "full": ("Fully charged", "Şarj tamamlandı", "#68da99"),
    "low20": ("Low battery", "Düşük pil", "#ffdc56"),
    "low10": ("Low battery", "Düşük pil", "#ffa351"),
    "critical5": ("Critical battery", "Kritik pil", "#ff656c"),
}


class MonitorInfo(c.Structure):
    _fields_ = [("size", wt.DWORD), ("bounds", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


@lru_cache(maxsize=16)
def font(size):
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts/segoeui.ttf"), size)


def card(event, language, dpi):
    scale = dpi / 96
    n = lambda x: round(x * scale)
    image = Image.new("RGBA", (n(310), n(80)))
    draw = ImageDraw.Draw(image)
    def box(*coords):
        return tuple(map(n, coords))
    en, tr, accent = LABELS[event.event]
    draw.rounded_rectangle(box(0, 0, 309, 79), n(15), fill=(23,26,31,239), outline=(82,88,97,228))
    line = max(1, n(2))
    if event.kind == "keyboard":
        draw.rounded_rectangle(box(16,26,42,43), n(3), outline=accent, width=line)
        for y in (31,36):
            for x in (21,27,33):
                draw.rectangle(box(x,y,x+2,y+1), fill=accent)
    elif event.kind == "headset":
        draw.arc(box(17,20,42,49), 180, 360, fill=accent, width=line)
        for x in (17,36):
            draw.rounded_rectangle(box(x,34,x+6,46), n(2), outline=accent,width=line)
    else:
        draw.rounded_rectangle(box(20,19,38,48), n(9), outline=accent,width=line)
        draw.line(box(29,24,29,31), fill=accent,width=line)
    draw.text(box(55,11),event.name,font=font(n(15)),fill="white")
    draw.text(box(55,34),tr if language == "tr" else en,font=font(n(13)),fill=accent)
    percent = f"%{event.level}" if language == "tr" else f"{event.level}%"
    draw.text(box(291,34),("≈" if event.approximate else "")+percent,anchor="ra",font=font(n(13)),fill="white")
    draw.rounded_rectangle(box(18,62,291,65), n(2), fill="#434952")
    end = 18 + 273 * event.level / 100
    if event.level:
        draw.rounded_rectangle(box(18,62,end,65), n(2), fill=accent)
    return image


class BatteryOSD:
    def __init__(self, wake):
        self.wake = wake
        self.lock = Lock()
        self.options = DEFAULT_OSD.copy()
        self.queue = deque(maxlen=24)
        self.active = self.window = None

    def configure(self, options):
        with self.lock:
            self.options = dict(options)
            self.queue = deque((item for item in self.queue if self.allowed(item[0])), maxlen=24)
        self.wake()

    def allowed(self, event):
        return self.options["enabled"] and self.options[event.event]

    def submit(self, event, language):
        with self.lock:
            latest = next((queued for queued, _ in reversed(self.queue)
                           if (queued.kind, queued.name) == (event.kind, event.name)), None)
            if not self.allowed(event) or latest == event:
                return False
            self.queue.append((event, language))
        self.wake()
        return True

    def close(self, owner):
        user.KillTimer(H(owner), OSD_TIMER)
        if self.window:
            user.DestroyWindow(H(self.window))
        self.window = self.active = None

    def tick(self, owner):
        now = time.monotonic()
        with self.lock:
            if self.active and (not self.allowed(self.active) or now - self.started >= 3.4):
                self.close(owner)
            if not self.active:
                if not self.queue:
                    return
                self.active, language = self.queue.popleft()
                self.started = now
                try:
                    self.open(language)
                except Exception:
                    self.close(owner)
                    raise
        elapsed = now - self.started
        fade = max(0, min(1, elapsed / .24, (3.4-elapsed) / .30))
        fade = fade * fade * (3-2*fade)
        image = self.image
        if self.active.event == "charging":
            image = image.copy()
            draw = ImageDraw.Draw(image)
            scale = self.dpi/96
            end = round((18+273*self.active.level/100)*scale)
            x = round(18*scale + (elapsed % 1.15)/1.15 * (end-18*scale))
            if x < end:
                draw.line((x,round(64*scale),min(x+round(12*scale),end),round(64*scale)),
                          fill="#bce4ff",width=max(1,round(2*scale)))
        paint_layer(self.window,image,opacity=round(fade*255))
        user.SetWindowPos(H(self.window), H(-1), self.x,self.y,image.width,image.height,0x0050)
        delay = 30 if elapsed < .25 or elapsed >= 3.09 or self.active.event == "charging" else max(1,int((3.1-elapsed)*1000))
        user.SetTimer(H(owner),OSD_TIMER,delay,None)

    def open(self, language):
        # With no window, MONITOR_DEFAULTTOPRIMARY selects the Windows main display.
        user.MonitorFromWindow.restype = H
        monitor = user.MonitorFromWindow(None, 1)
        info = MonitorInfo(c.sizeof(MonitorInfo))
        if not user.GetMonitorInfoW(H(monitor),c.byref(info)):
            raise c.WinError(c.get_last_error())
        area = info.bounds
        self.window = user.CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_LAYERED | 0x80,
            "STATIC","Peripheral Studio Battery OSD",0x80000000,area.left,area.top,1,1,None,None,None,None)
        if not self.window:
            raise c.WinError(c.get_last_error())
        self.dpi = user.GetDpiForWindow(H(self.window)) or 96
        self.image = card(self.active, language, self.dpi)
        self.x = (area.left + area.right - self.image.width)//2
        self.y = area.bottom - round(80*self.dpi/96) - self.image.height


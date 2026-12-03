"""Render the current low batteries together on the primary Windows taskbar."""
import ctypes as c
from ctypes import wintypes as wt
import os
from pathlib import Path
import winreg

from PIL import Image, ImageDraw, ImageFont

user = c.WinDLL("user32", use_last_error=True)
gdi = c.WinDLL("gdi32", use_last_error=True)
for fn in (user.FindWindowW, user.FindWindowExW, user.CreateWindowExW, gdi.CreateDIBSection,
           gdi.CreateCompatibleDC, gdi.SelectObject):
    fn.restype = c.c_void_p
user.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                 c.c_int, c.c_int, c.c_int, c.c_int, wt.HWND,
                                 wt.HMENU, wt.HINSTANCE, c.c_void_p]
WS_EX_LAYERED = 0x80000
WS_EX_TRANSPARENT = 0x20
WS_EX_NOACTIVATE = 0x08000000
H = c.c_void_p
TIMER = 0x4B1
TITLE = "Peripheral Studio Battery"


def render(levels, dpi, light):
    # Draw at double resolution so the outlines remain smooth at small sizes.
    scale = dpi / 96
    n = lambda x: round(x * scale * 2)
    image = Image.new("RGBA", (n(58 * len(levels)), n(26)))
    draw = ImageDraw.Draw(image)
    ink = "#202020" if light else "#FAFAFA"
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / "segoeui.ttf"), n(15))
    for index, (key, level) in enumerate(levels):
        x = index * 58 + 2
        def rect(a,b,d,e):
            return n(x+a), n(b), n(x+d), n(e)
        width = max(1,n(1.5))
        if key == "g733":
            draw.arc(rect(0,5,15,20),180,360,fill=ink,width=width)
            for side in (0,11):
                draw.rounded_rectangle(rect(side,13,side+4,20),n(1),outline=ink,width=width)
        elif key == "aerox-3":
            draw.rounded_rectangle(rect(2,4,14,21),n(5),outline=ink,width=width)
            draw.line(rect(8,6,8,11),fill=ink,width=width)
        else:
            draw.rounded_rectangle(rect(0,8,16,19),n(2),outline=ink,width=width)
            for col in (4,8,12):
                draw.point((n(x+col),n(12)), fill=ink)
        draw.text((n(x+20),n(13)),f"{level}%",font=font,fill=ink,anchor="lm")
    return image.resize((round(image.width/2),round(image.height/2)),Image.Resampling.LANCZOS)


class TaskbarBattery:
    def __init__(self):
        self.window = None
        self.frame = None
        self.placement = None

    def close(self):
        if self.window and user.IsWindow(H(self.window)):
            user.DestroyWindow(H(self.window))
        self.__init__()

    def refresh(self, levels):
        bar = user.FindWindowW("Shell_TrayWnd", None)
        tray = user.FindWindowExW(H(bar), None, "TrayNotifyWnd", None) if bar else None
        if not levels or not tray:
            self.close()
            return
        if self.window and not user.IsWindow(H(self.window)):
            self.close()
        dpi = user.GetDpiForWindow(H(bar)) or 96
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as theme:
                light = bool(winreg.QueryValueEx(theme, "SystemUsesLightTheme")[0])
        except OSError:
            light = False
        frame = (tuple((key, value[1]) for key,value in levels.items()), dpi, light)
        bounds, notification = wt.RECT(), wt.RECT()
        if not user.GetClientRect(H(bar),c.byref(bounds)) or not user.GetWindowRect(H(tray),c.byref(notification)):
            self.close()
            return
        anchor = wt.POINT(notification.left,notification.top)
        user.ScreenToClient(H(bar),c.byref(anchor))
        width, height = round(58*len(levels)*dpi/96), round(26*dpi/96)
        x, y = anchor.x-width-round(4*dpi/96), (bounds.bottom-height)//2
        if x < 0 or y < 0 or bounds.right < bounds.bottom:
            self.close()
            return
        if not self.window:
            self.window = user.CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_LAYERED | WS_EX_TRANSPARENT,
                                               "STATIC", TITLE, 0x48000000,
                                               x,y,width,height,H(bar),None,None,None)
            if not self.window:
                raise c.WinError(c.get_last_error())
        if self.frame != frame:
            image = render(*frame)
            paint_layer(self.window, image)
            self.frame = frame
        placement = (x,y,width,height)
        if placement != self.placement:
            if not user.SetWindowPos(H(self.window),None,*placement,0x0050):
                raise c.WinError(c.get_last_error())
            self.placement = placement



def paint_layer(window, image, opacity=255):
    # UpdateLayeredWindow expects premultiplied BGRA in a top-down DIB.
    header = (wt.DWORD * 10)(40, image.width, (-image.height) & 0xffffffff, 0x200001)
    pixels = H()
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise c.WinError(c.get_last_error())
    bitmap = previous = None
    try:
        bitmap = gdi.CreateDIBSection(H(dc), c.byref(header), 0, c.byref(pixels), None, 0)
        if not bitmap:
            raise c.WinError(c.get_last_error())
        data = image.convert("RGBa").tobytes("raw", "BGRa")
        c.memmove(pixels, data, len(data))
        previous = gdi.SelectObject(H(dc), H(bitmap))
        if not previous:
            raise c.WinError(c.get_last_error())
        size = wt.SIZE(image.width, image.height)
        blend = (c.c_ubyte * 4)(0, 0, opacity, 1)
        if not user.UpdateLayeredWindow(H(window), None, None, c.byref(size), H(dc),
                                        c.byref(wt.POINT()), 0, c.byref(blend), 2):
            raise c.WinError(c.get_last_error())
    finally:
        if previous:
            gdi.SelectObject(H(dc), H(previous))
        if bitmap:
            gdi.DeleteObject(H(bitmap))
        gdi.DeleteDC(H(dc))

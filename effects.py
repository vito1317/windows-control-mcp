"""操作特效：AI 操作滑鼠/鍵盤時，在螢幕上疊加可穿透點擊的動畫。

- Scene 只負責「某個時間點該畫什麼」，不碰 Win32，因此也能用來產生示範 GIF。
- Overlay 在背景執行緒把 Scene 畫到透明視窗；閒置時會銷毀視窗，不耗 CPU。
設定環境變數 WINDOWS_CONTROL_EFFECTS=0 可停用。
"""

from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time
from collections import deque
from ctypes import wintypes
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

# 刻意維持單色、無光暈：像錄影教學的游標標示，而不是科幻介面
ACCENT, SECONDARY = (222, 74, 44), (43, 98, 184)
BUTTON_COLORS = {"left": ACCENT, "right": SECONDARY, "middle": SECONDARY}

TRAIL, CLICK, SCROLL, HUD, LINGER = 0.22, 0.38, 0.40, 1.3, 0.6  # 各特效持續秒數


def enabled() -> bool:
    return os.environ.get("WINDOWS_CONTROL_EFFECTS", "1").strip().lower() not in {"0", "false", "no", "off"}


def ease_in_out(t: float) -> float:
    return 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def _ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


# ---------------------------------------------------------------------------
# Sprites
# ---------------------------------------------------------------------------
@lru_cache(maxsize=512)
def _disc(radius: float, alpha: int) -> Image.Image:
    """反鋸齒圓點（灰階遮罩）。"""
    ss = 4
    half = math.ceil(radius) + 1
    mask = Image.new("L", (half * 2 * ss,) * 2)
    c, r = half * ss, radius * ss
    ImageDraw.Draw(mask).ellipse((c - r, c - r, c + r, c + r), fill=alpha)
    return mask.resize((half * 2, half * 2), Image.Resampling.BOX)


def _tint(mask: Image.Image, color) -> Image.Image:
    img = Image.new("RGBA", mask.size, tuple(color) + (0,))
    img.putalpha(mask)
    return img


def _ring(radius: float, width: float, color, alpha: float) -> Image.Image:
    ss = 3
    half = math.ceil(radius + width + 2)
    mask = Image.new("L", (half * 2 * ss,) * 2)
    box = [(half - radius) * ss, (half - radius) * ss, (half + radius) * ss, (half + radius) * ss]
    ImageDraw.Draw(mask).ellipse(box, outline=round(255 * max(0, min(1, alpha))), width=max(1, round(width * ss)))
    return _tint(mask.resize((half * 2, half * 2), Image.Resampling.BOX), color)


def _fade(img: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 1:
        return img
    out = img.copy()
    out.putalpha(img.getchannel("A").point([round(i * max(0, alpha)) for i in range(256)]))
    return out


@lru_cache(maxsize=8)
def _font(size: int):
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("msjh.ttc", "segoeui.ttf"):
        try:
            return ImageFont.truetype(os.path.join(fonts, name), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


@lru_cache(maxsize=32)
def _hud_image(keys: tuple[str, ...], scale: float) -> Image.Image:
    """底部的按鍵提示：淺色底、細邊框、淡陰影。"""
    ss = 2
    u = scale * ss
    font = _font(round(17 * u))
    pad_x, pad_y, gap, margin, line = round(18 * u), round(11 * u), round(9 * u), round(12 * u), round(20 * u)
    parts = [p for k in keys for p in ("+", k)][1:] if "字" not in keys[-1] else list(keys)
    widths = [round(font.getlength(p)) for p in parts]
    w, h = sum(widths) + gap * (len(parts) - 1) + pad_x * 2, line + pad_y * 2
    size, radius = (w + margin * 2, h + margin * 2), round(7 * u)
    box = (margin, margin, margin + w, margin + h)

    shadow = Image.new("L", size)
    ImageDraw.Draw(shadow).rounded_rectangle((box[0], box[1] + 2 * u, box[2], box[3] + 2 * u), radius=radius, fill=70)
    img = _tint(shadow.filter(ImageFilter.GaussianBlur(4 * u)), (0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, radius=radius, fill=(249, 249, 249, 255), outline=(205, 205, 205, 255), width=max(1, round(u)))
    x = margin + pad_x
    for part, pw in zip(parts, widths):
        d.text((x, margin + h / 2), part, font=font, fill=(150, 150, 150) if part == "+" else (32, 32, 32), anchor="lm")
        x += pw + gap
    return img.resize((size[0] // ss, size[1] // ss), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------
class Scene:
    def __init__(self, scale: float = 1.0):
        self.scale = scale
        self.lock = threading.RLock()
        self.trail: deque = deque()
        self.clicks: list = []
        self.scrolls: list = []
        self.hud: tuple | None = None
        self.pos: tuple | None = None
        self.last_active = -math.inf
        self.pressed = False

    # -- 事件 --
    def touch(self, now: float) -> None:
        with self.lock:
            if now - self.last_active > LINGER:
                self.trail.clear()
            self.last_active = now

    def cursor(self, now: float, x: int, y: int) -> None:
        with self.lock:
            self.pos = (x, y)
            self.trail.append((now, x, y))
            while self.trail and now - self.trail[0][0] > TRAIL:
                self.trail.popleft()

    def click(self, now: float, x: int, y: int, button: str) -> None:
        with self.lock:
            self.touch(now)
            self.clicks.append((now, x, y, BUTTON_COLORS.get(button, ACCENT)))

    def scroll(self, now: float, dx: int, dy: int) -> None:
        with self.lock:
            self.touch(now)
            self.scrolls = [(now, dx, dy)]

    def keys(self, now: float, keys: tuple[str, ...]) -> None:
        with self.lock:
            # 連續按鍵時不重播進場動畫
            started = self.hud[0] if self.hud and now - self.hud[1] < HUD - 0.3 else now
            self.hud = (started, now, keys)

    def prune(self, now: float) -> None:
        self.clicks = [c for c in self.clicks if now - c[0] < CLICK]
        self.scrolls = [s for s in self.scrolls if now - s[0] < SCROLL]
        if self.hud and now - self.hud[1] >= HUD:
            self.hud = None

    def cursor_active(self, now: float) -> bool:
        return self.pressed or now - self.last_active < LINGER or bool(self.clicks or self.scrolls)

    def active(self, now: float) -> bool:
        with self.lock:
            self.prune(now)
            return self.cursor_active(now) or self.hud is not None

    # -- 繪製：回傳 (RGBA 圖, left, top) 或 None --
    def render_cursor(self, now: float):
        with self.lock:
            self.prune(now)
            if self.pos is None or not self.cursor_active(now):
                return None
            pos, trail, pressed = self.pos, list(self.trail), self.pressed
            clicks, scrolls = list(self.clicks), list(self.scrolls)
            idle = 0.0 if pressed else now - self.last_active
        s = self.scale
        pad = math.ceil(64 * s)
        points = [pos] + [(x, y) for _, x, y in trail] + [(c[1], c[2]) for c in clicks]
        left, top = min(p[0] for p in points) - pad, min(p[1] for p in points) - pad
        size = (max(p[0] for p in points) + pad - left, max(p[1] for p in points) + pad - top)

        # 拖尾：一筆由粗到細的線。用 lighter 疊合，重疊處才不會變深
        mask = Image.new("L", size)
        for (t0, x0, y0), (t1, x1, y1) in zip(trail, trail[1:]):
            if (x0, y0) == (x1, y1):
                continue
            steps = max(1, int(math.hypot(x1 - x0, y1 - y0) / max(1, 1.5 * s)))
            for i in range(steps):
                f = i / steps
                rest = 1 - min(1.0, max(0.0, (now - (t0 + (t1 - t0) * f)) / TRAIL))
                dot = _disc(max(0.5, round(3 * rest * s * 4) / 4), round(rest * 10) * 17)
                x = round(x0 + (x1 - x0) * f - left - dot.width / 2)
                y = round(y0 + (y1 - y0) * f - top - dot.height / 2)
                area = (x, y, x + dot.width, y + dot.height)
                mask.paste(ImageChops.lighter(mask.crop(area), dot), area)
        img = _tint(mask, ACCENT)

        def put(sprite: Image.Image, x: float, y: float) -> None:
            img.alpha_composite(sprite, (round(x - left - sprite.width / 2), round(y - top - sprite.height / 2)))

        # 游標底下的半透明圓點；按住時縮小並加深
        fade = max(0.0, min(1.0, (LINGER - idle) / 0.25))
        if fade > 0:
            put(_tint(_disc((12 if pressed else 16) * s, round((120 if pressed else 70) * fade)), ACCENT), *pos)

        # 點擊：一圈向外散開
        for t0, x, y, color in clicks:
            t = min(1.0, max(0.0, (now - t0) / CLICK))
            put(_ring((14 + 16 * _ease_out(t)) * s, 2.2 * s, color, 1 - t**2), x, y)

        # 捲動：游標旁一個小箭頭往捲動方向移動
        for t0, dx, dy in scrolls:
            t = min(1.0, max(0.0, (now - t0) / SCROLL))
            d = (26 + 10 * _ease_out(t)) * s
            put(_chevron(dx, dy, s, ACCENT, round(1 - t**3, 1)), pos[0] + dx * d, pos[1] + dy * d)
        return img, left, top

    def render_hud(self, now: float, center_x: int, bottom: int):
        with self.lock:
            self.prune(now)
            if not self.hud:
                return None
            started, updated, keys = self.hud
        appear = _ease_out(min(1.0, max(0.0, (now - started) / 0.14)))
        leave = max(0.0, min(1.0, (HUD - (now - updated)) / 0.2))
        img = _fade(_hud_image(keys, self.scale), appear * leave)
        rise = round((1 - appear) * 6 * self.scale)
        return img, center_x - img.width // 2, bottom - img.height + rise


@lru_cache(maxsize=256)
def _chevron(dx: int, dy: int, scale: float, color, alpha: float) -> Image.Image:
    ss, half = 3, round(12 * scale)
    mask = Image.new("L", (half * 2 * ss,) * 2)
    c, r = half * ss, 6 * scale * ss
    tip = (c + dx * r / 2, c + dy * r / 2)
    back = (c - dx * r / 2, c - dy * r / 2)
    pts = [(back[0] - dy * r, back[1] - dx * r), tip, (back[0] + dy * r, back[1] + dx * r)]
    ImageDraw.Draw(mask).line(pts, fill=round(255 * alpha), width=round(2.4 * scale * ss), joint="curve")
    img = Image.new("RGBA", (half * 2, half * 2), tuple(color) + (0,))
    img.putalpha(mask.resize(img.size, Image.Resampling.BOX))
    return img


# ---------------------------------------------------------------------------
# Win32 overlay
# ---------------------------------------------------------------------------
class _BLEND(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


# 使用獨立的 WinDLL 實例，argtypes 才不會影響 server.py
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_g32 = ctypes.WinDLL("gdi32", use_last_error=True)
_H, _I, _P = wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p
_u32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, _I, _I, _I, _I, _H, _H, _H, _P)
_u32.CreateWindowExW.restype = _H
_u32.DestroyWindow.argtypes = (_H,)
_u32.ShowWindow.argtypes = (_H, _I)
_u32.SetWindowDisplayAffinity.argtypes = (_H, wintypes.DWORD)
_u32.UpdateLayeredWindow.argtypes = (_H, _H, _P, _P, _H, _P, wintypes.DWORD, _P, wintypes.DWORD)
_u32.PeekMessageW.argtypes = (_P, _H, wintypes.UINT, wintypes.UINT, wintypes.UINT)
_u32.DispatchMessageW.argtypes = (_P,)
_g32.CreateCompatibleDC.argtypes = (_H,)
_g32.CreateCompatibleDC.restype = _H
_g32.CreateDIBSection.argtypes = (_H, _P, wintypes.UINT, ctypes.POINTER(_P), _H, wintypes.DWORD)
_g32.CreateDIBSection.restype = _H
_g32.SelectObject.argtypes = (_H, _H)
_g32.SelectObject.restype = _H
_g32.DeleteObject.argtypes = (_H,)
_g32.DeleteDC.argtypes = (_H,)


class _Layer:
    """一個可穿透點擊、不搶焦點、支援逐像素透明的置頂視窗。"""

    def __init__(self):
        # LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE；WS_POPUP
        self.hwnd = _u32.CreateWindowExW(0x080800A8, "Static", None, 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        # 不出現在截圖中，避免干擾 AI 判讀畫面
        if not os.environ.get("WINDOWS_CONTROL_EFFECTS_CAPTURE"):
            _u32.SetWindowDisplayAffinity(self.hwnd, 0x11)
        self.visible = False

    def show(self, frame) -> None:
        if frame is None:
            if self.visible:
                _u32.ShowWindow(self.hwnd, 0)
                self.visible = False
            return
        img, left, top = frame
        w, h = img.size
        data = img.convert("RGBa").tobytes("raw", "BGRa")
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32)
        bits = _P()
        dc = _g32.CreateCompatibleDC(None)
        bmp = _g32.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp:
                return
            old = _g32.SelectObject(dc, bmp)
            ctypes.memmove(bits, data, len(data))
            _u32.UpdateLayeredWindow(
                self.hwnd, None, ctypes.byref(wintypes.POINT(left, top)), ctypes.byref(wintypes.SIZE(w, h)),
                dc, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(_BLEND(0, 0, 255, 1)), 2)
            _g32.SelectObject(dc, old)
        finally:
            if bmp:
                _g32.DeleteObject(bmp)
            _g32.DeleteDC(dc)
        if not self.visible:
            _u32.ShowWindow(self.hwnd, 8)  # SW_SHOWNA
            self.visible = True

    def close(self) -> None:
        _u32.DestroyWindow(self.hwnd)


class Overlay:
    """server 使用的介面；特效出錯只會停用自己，不影響操作。"""

    def __init__(self):
        self.on = enabled()
        self.frames = 0
        self._wake = threading.Event()
        if self.on:
            try:
                scale = max(1.0, _u32.GetDpiForSystem() / 96)
            except Exception:
                scale = 1.0
            self.scene = Scene(scale)
            threading.Thread(target=self._run, name="effects", daemon=True).start()

    def _emit(self, method: str, *args) -> None:
        if self.on:
            getattr(self.scene, method)(time.perf_counter(), *args)
            self._wake.set()

    def touch(self) -> None:
        self._emit("touch")

    def click(self, x: int, y: int, button: str) -> None:
        self._emit("click", x, y, button)

    def scroll(self, dx: int, dy: int) -> None:
        self._emit("scroll", dx, dy)

    def keys(self, *keys: str) -> None:
        self._emit("keys", tuple(keys))

    def press(self, down: bool) -> None:
        if self.on:
            self.scene.pressed = down
            self.touch()

    def _run(self) -> None:
        try:
            while True:
                self._wake.wait()
                self._wake.clear()
                self._animate()
        except Exception as e:
            self.on = False
            print(f"[windows-control] 特效已停用：{e}", file=sys.stderr, flush=True)

    def _animate(self) -> None:
        layers = [_Layer(), _Layer()]
        msg, point = wintypes.MSG(), wintypes.POINT()
        try:
            while self.scene.active(now := time.perf_counter()):
                while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    _u32.DispatchMessageW(ctypes.byref(msg))
                if _u32.GetCursorPos(ctypes.byref(point)):
                    self.scene.cursor(now, point.x, point.y)
                layers[0].show(self.scene.render_cursor(now))
                width, height = _u32.GetSystemMetrics(0), _u32.GetSystemMetrics(1)
                layers[1].show(self.scene.render_hud(now, width // 2, round(height * 0.9)))
                self.frames += 1
                time.sleep(max(0.001, 1 / 60 - (time.perf_counter() - now)))
        finally:
            for layer in layers:
                layer.close()

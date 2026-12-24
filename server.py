"""Windows Control MCP server.

提供滑鼠、鍵盤、螢幕截圖、視窗管理、程序管理、剪貼簿與 PowerShell 指令等工具。
座標一律使用實體螢幕像素（已啟用 Per-Monitor DPI awareness）。
"""

from __future__ import annotations

import ctypes
import functools
import io
import math
import os
import re
import shutil
import subprocess
import time
from ctypes import wintypes

import updater

if __name__ == "__main__":
    updater.startup()  # 必須在載入第三方套件前執行

import admin
import effects
import psutil
import screen_text
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from PIL import ImageGrab

# ---------------------------------------------------------------------------
# Win32 setup
# ---------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)

try:  # 讓座標與截圖都是實體像素
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
WHEEL_DELTA = 120


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT


def _send(*inputs: INPUT) -> None:
    # 前景是管理員視窗時，SendInput 會回報成功但輸入被默默丟棄，所以要先檢查
    if blocked := _elevation_problem():
        raise ToolError(blocked)
    arr = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
        env = _environment()
        raise ToolError("Windows 拒絕了模擬輸入。" + "；".join(env["problems"]) + f" 環境：{env}")


def _mouse(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0))


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, scan, flags, 0, 0))


# 虛擬鍵碼
VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "pause": 0x13,
    "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
    "del": 0x2E, "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "numlock": 0x90, "scrolllock": 0x91,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "nexttrack": 0xB0, "prevtrack": 0xB1, "playpause": 0xB3,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"})
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}


def _vk(name: str) -> int:
    k = name.strip().lower()
    if k not in VK:
        raise ToolError(f"未知按鍵: {name!r}。可用: {', '.join(sorted(VK))}")
    return VK[k]


def _key_flags(vk: int) -> int:
    return KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0


# ---------------------------------------------------------------------------
# Window helpers
# ---------------------------------------------------------------------------
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
WM_CLOSE = 0x0010


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _rect(hwnd) -> dict:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return {"left": r.left, "top": r.top, "width": r.right - r.left, "height": r.bottom - r.top}


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _windows() -> list[dict]:
    out: list[dict] = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            title = _title(hwnd)
            if title:
                pid = _pid(hwnd)
                try:
                    proc = psutil.Process(pid).name()
                except Exception:
                    proc = "?"
                out.append({
                    "hwnd": int(hwnd), "title": title, "pid": pid, "process": proc,
                    "minimized": bool(user32.IsIconic(hwnd)), **_rect(hwnd),
                })
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def _find_window(hwnd: int | None, title: str | None) -> int:
    if hwnd:
        if not user32.IsWindow(hwnd):
            raise ToolError(f"hwnd {hwnd} 不存在")
        return hwnd
    if title:
        t = title.lower()
        for w in _windows():
            if t in w["title"].lower():
                return w["hwnd"]
        raise ToolError(f"找不到標題包含 {title!r} 的視窗")
    raise ToolError("請提供 hwnd 或 title")


# ---------------------------------------------------------------------------
# Cursor helpers / diagnostics
# ---------------------------------------------------------------------------
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.CloseDesktop.argtypes = (wintypes.HANDLE,)


def _cursor() -> tuple[int, int] | None:
    p = wintypes.POINT()
    return (p.x, p.y) if user32.GetCursorPos(ctypes.byref(p)) else None


def _virtual_screen() -> tuple[int, int, int, int]:
    left, top, width, height = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    return left, top, width, height


advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
advapi32.GetTokenInformation.argtypes = (
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))


def _is_elevated(pid: int) -> bool | None:
    """程序是否以系統管理員身分執行；無法判斷時回傳 None。"""
    proc = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(proc, 0x0008, ctypes.byref(token)):
            # 一般權限無法讀取較高權限程序的 token
            return True if ctypes.get_last_error() == 5 else None
        value, size = wintypes.DWORD(), wintypes.DWORD()
        ok = advapi32.GetTokenInformation(token, 20, ctypes.byref(value), 4, ctypes.byref(size))
        return bool(value.value) if ok else None
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(proc)


def _elevation_problem() -> str | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd or ctypes.windll.shell32.IsUserAnAdmin() or not _is_elevated(_pid(hwnd)):
        return None
    return (f"前景視窗「{_title(hwnd)}」以系統管理員身分執行，但 server 沒有，Windows 會擋下模擬輸入；"
            "請用 focus_window 切換到其他視窗，或呼叫 request_admin 取得權限（只需使用者授權一次）")


def _environment() -> dict:
    session = wintypes.DWORD()
    kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    desktop = user32.OpenInputDesktop(0, False, 0x0001)
    if desktop:
        user32.CloseDesktop(desktop)
    problems = []
    if session.value == 0:
        problems.append("server 在 Session 0（服務 / SSH / 排程）執行，碰不到使用者桌面；請在登入的桌面中啟動 MCP client")
    elif not desktop:
        problems.append("無法存取目前桌面：螢幕可能已鎖定、正顯示 UAC 提示，或遠端桌面已中斷連線")
    admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    hwnd = user32.GetForegroundWindow()
    elevated = _is_elevated(_pid(hwnd)) if hwnd else None
    if blocked := _elevation_problem():
        problems.append(blocked)
    return {
        "session_id": session.value,
        "foreground_window": _title(hwnd) if hwnd else None,
        "foreground_is_admin": elevated,
        "input_desktop_accessible": bool(desktop),
        "remote_desktop": bool(user32.GetSystemMetrics(0x1000)),
        "server_is_admin": admin,
        "problems": problems,
    }


fx = effects.Overlay()


def _glide(x: int, y: int) -> None:
    """特效開啟時讓游標平滑滑向目標（最多約 0.4 秒）；最後的定位與驗證由 _move_to 負責。"""
    start = _cursor()
    if not fx.on or start is None:
        return
    fx.touch()
    distance = math.hypot(x - start[0], y - start[1])
    if distance < 4:
        return
    duration = min(0.4, 0.12 + distance / 4000)
    began = time.perf_counter()
    while (t := (time.perf_counter() - began) / duration) < 1:
        e = effects.ease_in_out(t)
        bow = 0.05 * math.sin(math.pi * e)  # 微微的弧線，比直線自然
        px = start[0] + (x - start[0]) * e + (y - start[1]) * bow
        py = start[1] + (y - start[1]) * e - (x - start[0]) * bow
        if not user32.SetCursorPos(round(px), round(py)):
            return
        time.sleep(0.008)


def _move_to(x: float, y: float) -> tuple[int, int]:
    """移動游標並確認真的到位；失敗時丟出含原因的錯誤，不假裝成功。"""
    x, y = round(x), round(y)
    left, top, width, height = _virtual_screen()
    if not (left <= x < left + width and top <= y < top + height):
        raise ToolError(f"({x}, {y}) 超出螢幕範圍：left={left}, top={top}, width={width}, height={height}")

    def arrived() -> bool:
        pos = _cursor()
        return pos is not None and abs(pos[0] - x) <= 2 and abs(pos[1] - y) <= 2

    _glide(x, y)
    user32.SetCursorPos(x, y)
    if arrived():
        return x, y
    # 備援：改用 SendInput 絕對座標
    move = _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
    move.mi.dx = round((x - left) * 65535 / max(1, width - 1))
    move.mi.dy = round((y - top) * 65535 / max(1, height - 1))
    user32.SendInput(1, ctypes.byref(move), ctypes.sizeof(INPUT))
    time.sleep(0.03)
    if arrived():
        return x, y
    env = _environment()
    reason = "；".join(env["problems"]) or "可能是使用者正在移動滑鼠，或前景程式鎖住了游標"
    raise ToolError(f"滑鼠沒有移到 ({x}, {y})，目前在 {_cursor()}。{reason}。環境：{env}")


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------
mcp = MCPServer("windows-control")
ELEVATED_TOOLS: dict = {}  # 可交給管理員小幫手執行的工具


def _call_admin(name: str, args: dict):
    try:
        return admin.call(name, args)
    except admin.AdminError as e:
        raise ToolError(str(e))


def elevatable(fn):
    """取得管理員權限後，自動改由小幫手執行；若工具有 admin 參數，則只在 admin=True 時才交給它。"""
    ELEVATED_TOOLS[fn.__name__] = fn

    @functools.wraps(fn)
    def wrapper(**kwargs):
        if kwargs.get("admin", admin.connected()) and not admin.is_admin():
            return _call_admin(fn.__name__, kwargs)
        return fn(**kwargs)

    return wrapper


@mcp.tool()
def request_admin() -> str:
    """取得管理員權限，用來操作以管理員身分執行的視窗或執行需要權限的指令。只會跳出一次 UAC 視窗，
    由使用者按「是」；之後直到 server 關閉都不會再跳。只在真的需要時呼叫，使用者拒絕後不要重試。"""
    try:
        return admin.request()
    except admin.AdminError as e:
        raise ToolError(str(e))


# ----- Screen ---------------------------------------------------------------
@mcp.tool()
def get_screen_info() -> dict:
    """取得主螢幕解析度、虛擬桌面範圍（多螢幕）與目前滑鼠座標。"""
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return {
        "primary": {"width": user32.GetSystemMetrics(0), "height": user32.GetSystemMetrics(1)},
        "virtual": {
            "left": user32.GetSystemMetrics(76), "top": user32.GetSystemMetrics(77),
            "width": user32.GetSystemMetrics(78), "height": user32.GetSystemMetrics(79),
        },
        "cursor": {"x": p.x, "y": p.y},
    }


@mcp.tool()
@elevatable
def diagnose() -> dict:
    """檢查為什麼無法控制滑鼠/鍵盤：桌面 session、是否鎖定、遠端桌面、權限，並實際微移滑鼠測試（會移回原位）。"""
    env = _environment()
    start = _cursor()
    if start is None:
        env["mouse_move_ok"] = False
        return env
    left, _, width, _ = _virtual_screen()
    try:
        _move_to(start[0] + (10 if start[0] + 10 < left + width else -10), start[1])
        _move_to(*start)
        env["mouse_move_ok"] = True
    except ToolError as e:
        env["mouse_move_ok"] = False
        env["error"] = str(e)
    return env


@mcp.tool()
def screenshot(
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    all_screens: bool = False,
    max_width: int = 1600,
) -> list:
    """擷取螢幕畫面。可指定區域 (left, top, width, height)，否則擷取主螢幕
    (all_screens=True 則擷取所有螢幕)。圖片若超過 max_width 會等比縮小；
    回傳文字會註明縮放比例，點擊時請把圖片座標除以 scale 並加上 origin 換回螢幕座標。"""
    bbox = None
    if None not in (left, top, width, height):
        bbox = (left, top, left + width, top + height)
    img = ImageGrab.grab(bbox=bbox, all_screens=all_screens)
    if bbox:
        origin = (left, top)
    elif all_screens:
        origin = (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77))
    else:
        origin = (0, 0)
    w, h = img.size
    scale = 1.0
    if max_width and w > max_width:
        scale = max_width / w
        img = img.resize((max_width, round(h * scale)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=80)
    info = (
        f"原始尺寸 {w}x{h}，origin={origin}，scale={scale:.4f}。"
        f" 螢幕座標 = origin + 圖片座標 / scale"
    )
    return [info, Image(data=buf.getvalue(), format="jpeg")]


@mcp.tool()
@elevatable
def read_window(hwnd: int | None = None, title: str | None = None, limit: int = 300) -> dict:
    """讀取視窗內的文字與控制項（按鈕、輸入框、連結…），附可直接點擊的螢幕座標。未指定則讀前景視窗。
    比截圖精準且省，請優先使用；若結果很少（遊戲、畫布、部分自繪程式）再改用 ocr_screen 或 screenshot。"""
    h = _find_window(hwnd, title) if hwnd or title else user32.GetForegroundWindow()
    if not h:
        raise ToolError("目前沒有前景視窗")
    try:
        return {"hwnd": int(h), "window": _title(h), **screen_text.read_controls(int(h), limit)}
    except Exception as e:
        raise ToolError(f"無法讀取視窗內容：{e}")


@mcp.tool()
def ocr_screen(
    left: int | None = None, top: int | None = None, width: int | None = None, height: int | None = None,
) -> dict:
    """用 Windows 內建 OCR 辨識畫面文字，回傳每行文字與中心的螢幕座標。可指定區域，否則辨識主螢幕。"""
    region = None not in (left, top, width, height)
    img = ImageGrab.grab(bbox=(left, top, left + width, top + height) if region else None, all_screens=region)
    try:
        return screen_text.ocr(img, (left, top) if region else (0, 0), _ps)
    except Exception as e:
        raise ToolError(f"OCR 失敗：{e}")


# ----- Mouse ----------------------------------------------------------------
_BTN = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


@mcp.tool()
@elevatable
def mouse_move(x: float, y: float) -> str:
    """把滑鼠移到螢幕座標 (x, y)。小數會四捨五入。失敗時可用 diagnose 找原因。"""
    x, y = _move_to(x, y)
    return f"moved to ({x}, {y})"


@mcp.tool()
@elevatable
def mouse_click(
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    clicks: int = 1,
) -> str:
    """在 (x, y) 點擊滑鼠；未給座標則在目前位置點擊。button: left/right/middle，clicks=2 為雙擊。"""
    if button not in _BTN:
        raise ToolError("button 必須是 left / right / middle")
    if x is not None and y is not None:
        x, y = _move_to(x, y)
        time.sleep(0.03)
    down, up = _BTN[button]
    for _ in range(max(1, clicks)):
        _send(_mouse(down), _mouse(up))
        if pos := _cursor():
            fx.click(*pos, button)
        time.sleep(0.05)
    return f"{button} click x{clicks}" + (f" at ({x}, {y})" if x is not None else "")


@mcp.tool()
@elevatable
def mouse_drag(x1: float, y1: float, x2: float, y2: float, button: str = "left", duration: float = 0.3) -> str:
    """從 (x1, y1) 按住拖曳到 (x2, y2)。"""
    down, up = _BTN[button]
    _move_to(x1, y1)
    time.sleep(0.05)
    _send(_mouse(down))
    fx.press(True)
    try:
        steps = max(5, int(duration * 60))
        for i in range(1, steps + 1):
            t = effects.ease_in_out(i / steps)
            user32.SetCursorPos(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t))
            time.sleep(duration / steps)
    finally:
        fx.press(False)
        _send(_mouse(up))
    fx.click(round(x2), round(y2), button)
    return f"dragged ({x1},{y1}) -> ({x2},{y2})"


@mcp.tool()
@elevatable
def mouse_scroll(amount: int, x: float | None = None, y: float | None = None, horizontal: bool = False) -> str:
    """滾動滑鼠滾輪。amount 為格數：正值向上(或向右)，負值向下(或向左)。"""
    if x is not None and y is not None:
        _move_to(x, y)
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    _send(_mouse(flag, amount * WHEEL_DELTA))
    if amount:
        step = 1 if amount > 0 else -1
        fx.scroll(step if horizontal else 0, 0 if horizontal else -step)
    return f"scrolled {amount}"


# ----- Keyboard -------------------------------------------------------------
@mcp.tool()
@elevatable
def type_text(text: str, interval: float = 0.0) -> str:
    """在目前焦點輸入文字（支援中文等 Unicode，\\n 會送出 Enter）。"""
    # 只顯示字數，不顯示內容，避免密碼外洩
    fx.keys("輸入", f"{len(text)} 字")
    for ch in text:
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, flags=KEYEVENTF_KEYUP))
        else:
            for unit in ch.encode("utf-16-le").hex(" ", 2).split():
                code = int.from_bytes(bytes.fromhex(unit), "little")
                _send(_key(0, code, KEYEVENTF_UNICODE), _key(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        if interval:
            time.sleep(interval)
    return f"typed {len(text)} chars"


@mcp.tool()
@elevatable
def press_keys(keys: str, repeat: int = 1) -> str:
    """按下按鍵或組合鍵，用 + 連接，例如 "enter"、"ctrl+c"、"alt+tab"、"win+r"、"ctrl+shift+esc"。"""
    names = [k.strip() for k in keys.split("+")]
    vks = [_vk(k) for k in names]
    for _ in range(max(1, repeat)):
        downs = [_key(v, flags=_key_flags(v)) for v in vks]
        ups = [_key(v, flags=_key_flags(v) | KEYEVENTF_KEYUP) for v in reversed(vks)]
        _send(*downs, *ups)
        if len(names) == 1 and len(names[0]) == 1:
            fx.keys("•")  # 單一字元可能是密碼的一部分
        else:
            fx.keys(*(n.upper() if len(n) == 1 else n.capitalize() for n in names))
        time.sleep(0.05)
    return f"pressed {keys}" + (f" x{repeat}" if repeat > 1 else "")


# ----- Windows --------------------------------------------------------------
@mcp.tool()
@elevatable
def list_windows(filter: str | None = None) -> list[dict]:
    """列出所有可見且有標題的頂層視窗（hwnd、標題、程序、位置大小）。filter 可依標題/程序名稱過濾。"""
    ws = _windows()
    if filter:
        f = filter.lower()
        ws = [w for w in ws if f in w["title"].lower() or f in w["process"].lower()]
    return ws


@mcp.tool()
@elevatable
def get_active_window() -> dict:
    """取得目前前景（焦點）視窗資訊。"""
    hwnd = user32.GetForegroundWindow()
    return {"hwnd": int(hwnd or 0), "title": _title(hwnd), "pid": _pid(hwnd), **_rect(hwnd)}


@mcp.tool()
@elevatable
def focus_window(hwnd: int | None = None, title: str | None = None) -> str:
    """把視窗帶到前景並給予焦點。可用 hwnd 或標題的部分文字指定。"""
    h = _find_window(hwnd, title)
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    # 送一個 Alt 讓 Windows 允許切換前景視窗
    # （直接呼叫 SendInput：就算目前前景是管理員視窗也要能切走）
    alt = (INPUT * 2)(_key(0x12), _key(0x12, flags=KEYEVENTF_KEYUP))
    user32.SendInput(2, alt, ctypes.sizeof(INPUT))
    user32.SetForegroundWindow(h)
    time.sleep(0.1)
    if user32.GetForegroundWindow() != h:
        # 備援：最小化再還原通常能取得前景
        user32.ShowWindow(h, SW_MINIMIZE)
        user32.ShowWindow(h, SW_RESTORE)
        user32.SetForegroundWindow(h)
        time.sleep(0.3)
    if user32.GetForegroundWindow() != h:
        raise ToolError(f"無法把視窗 {h}（{_title(h)}）帶到前景，Windows 拒絕切換")
    return f"focused {h}: {_title(h)}"


@mcp.tool()
@elevatable
def window_action(action: str, hwnd: int | None = None, title: str | None = None) -> str:
    """對視窗執行動作：minimize / maximize / restore / close。"""
    h = _find_window(hwnd, title)
    a = action.lower()
    if a == "minimize":
        user32.ShowWindow(h, SW_MINIMIZE)
    elif a == "maximize":
        user32.ShowWindow(h, SW_MAXIMIZE)
    elif a == "restore":
        user32.ShowWindow(h, SW_RESTORE)
    elif a == "close":
        user32.PostMessageW(h, WM_CLOSE, 0, 0)
    else:
        raise ToolError("action 必須是 minimize / maximize / restore / close")
    return f"{a} {h}"


@mcp.tool()
@elevatable
def move_window(
    left: int, top: int, width: int, height: int,
    hwnd: int | None = None, title: str | None = None,
) -> str:
    """移動並調整視窗大小。"""
    h = _find_window(hwnd, title)
    user32.ShowWindow(h, SW_RESTORE)
    user32.MoveWindow(h, left, top, width, height, True)
    return f"moved {h} to {_rect(h)}"


# ----- Processes ------------------------------------------------------------
def _check_elevation(command: str) -> None:
    """擋下每次都會跳出 UAC 視窗的指令，改用只需授權一次的 request_admin。"""
    if not admin.is_admin() and re.search(
            r"-verb?\b\W*runas\b|\bverb\s*=\s*\W*runas\b|(^|[\s;|&])(sudo|gsudo)(\.exe)?\s", command, re.IGNORECASE):
        raise ToolError("這樣每次都會跳出授權視窗。請改為呼叫一次 request_admin，再以 admin=True 執行（不需要 RunAs / sudo）")


@mcp.tool()
@elevatable
def launch(target: str, args: list[str] | None = None, cwd: str | None = None, admin: bool = False) -> str:
    """啟動程式、開啟檔案或網址。target 可為 exe 路徑/名稱 (notepad, calc)、
    文件路徑、URL 或 shell: 路徑。admin=True 會以管理員權限啟動，需先呼叫 request_admin。"""
    _check_elevation(" ".join([target, *(args or [])]))
    exe = shutil.which(target)
    if args or (exe and exe.lower().endswith(".exe")):
        try:
            p = subprocess.Popen([exe or target, *(args or [])], cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE)
            return f"started pid {p.pid}"
        except OSError as e:
            if e.winerror == 740:  # 在跳出 UAC 之前就攔下來
                raise ToolError(f"{target} 需要管理員權限。請先呼叫 request_admin（只需授權一次），再以 admin=True 啟動")
            raise ToolError(f"無法啟動 {target}：{e}")
    try:
        os.startfile(target)
        return f"opened {target}"
    except OSError as e:
        if e.winerror == 1223:  # ERROR_CANCELLED
            raise ToolError("使用者拒絕了管理員授權（UAC），請勿重試，改問使用者要怎麼做")
        if e.winerror not in (2, 3):  # 只有找不到檔案時，才當成 shell 指令再試
            raise ToolError(f"無法開啟 {target}：{e}")
        p = subprocess.Popen(target, cwd=cwd, shell=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"started pid {p.pid}"


@mcp.tool()
@elevatable
def list_processes(filter: str | None = None, limit: int = 100) -> list[dict]:
    """列出程序（pid、名稱、記憶體 MB），依記憶體用量排序。filter 依名稱過濾。"""
    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        name = p.info["name"] or ""
        if filter and filter.lower() not in name.lower():
            continue
        mem = p.info["memory_info"]
        procs.append({"pid": p.info["pid"], "name": name, "mem_mb": round(mem.rss / 2**20, 1) if mem else 0})
    procs.sort(key=lambda x: x["mem_mb"], reverse=True)
    return procs[:limit]


@mcp.tool()
@elevatable
def kill_process(pid: int | None = None, name: str | None = None, force: bool = False) -> str:
    """結束程序（依 pid 或完整程序名稱，例如 notepad.exe）。force=True 則強制終止。"""
    targets = []
    if pid:
        targets = [psutil.Process(pid)]
    elif name:
        targets = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == name.lower()]
    if not targets:
        raise ToolError("找不到符合的程序")
    for p in targets:
        p.kill() if force else p.terminate()
    return f"{'killed' if force else 'terminated'} {[p.pid for p in targets]}"


# ----- Clipboard / shell ----------------------------------------------------
def _ps(script: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script],
        stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


@mcp.tool()
def get_clipboard() -> str:
    """讀取剪貼簿文字。"""
    return _ps("Get-Clipboard -Raw").stdout.rstrip("\r\n")


@mcp.tool()
def set_clipboard(text: str) -> str:
    """把文字寫入剪貼簿。"""
    p = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::InputEncoding=New-Object Text.UTF8Encoding $false; $t=[Console]::In.ReadToEnd(); Set-Clipboard -Value $t"],
        input=text, text=True, encoding="utf-8", capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if p.returncode:
        raise ToolError(p.stderr)
    return f"clipboard set ({len(text)} chars)"


@mcp.tool()
@elevatable
def run_powershell(command: str, timeout: float = 60, admin: bool = False) -> dict:
    """執行 PowerShell 指令並回傳 stdout / stderr / exit code。
    admin=True 會以管理員權限執行，需先呼叫 request_admin；不要用 RunAs / sudo。"""
    _check_elevation(command)
    p = _ps(command, timeout)
    return {"exit_code": p.returncode, "stdout": p.stdout[-20000:], "stderr": p.stderr[-5000:]}


@mcp.tool()
def wait(seconds: float) -> str:
    """等待指定秒數（等 UI 反應用）。"""
    time.sleep(min(seconds, 60))
    return f"waited {seconds}s"


if __name__ == "__main__":
    if updater.enabled():
        updater.start_background_update()
    mcp.run()

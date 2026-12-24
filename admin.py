"""只需授權一次的管理員小幫手。

server 本身維持一般權限。呼叫 request() 會跳出一次 UAC；使用者同意後，會啟動一個管理員權限的
小幫手程序，之後需要權限的工具都透過具名管道交給它執行。server 結束時管道中斷，小幫手也跟著結束。
"""

from __future__ import annotations

import ctypes
import json
import secrets
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener, arbitrary_address
from pathlib import Path

VERB = "runas"
DECLINE_COOLDOWN = 60  # 使用者拒絕後，這段時間內不再跳窗

_lock = threading.Lock()
_conn = None
_declined_at = float("-inf")


class AdminError(Exception):
    pass


class _SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


def is_admin() -> bool:
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def connected() -> bool:
    return _conn is not None


def request() -> str:
    """啟動小幫手（跳出一次 UAC）。"""
    global _conn, _declined_at
    if is_admin():
        return "server 已經有管理員權限"
    with _lock:
        if _conn is not None:
            return "已經取得管理員權限，不需要再次授權"
        if time.monotonic() - _declined_at < DECLINE_COOLDOWN:
            raise AdminError("使用者剛拒絕了管理員授權，請先詢問使用者，不要重試")

        key = secrets.token_hex(32)
        listener = Listener(arbitrary_address("AF_PIPE"), family="AF_PIPE", authkey=key.encode())
        accepted: list = []

        def accept() -> None:
            while not accepted:
                try:
                    accepted.append(listener.accept())
                except AuthenticationError:
                    continue
                except (OSError, EOFError):
                    return

        waiter = threading.Thread(target=accept, daemon=True)
        waiter.start()
        try:
            python = Path(sys.executable).with_name("pythonw.exe")
            info = _SHELLEXECUTEINFO(
                cbSize=ctypes.sizeof(_SHELLEXECUTEINFO), fMask=0x100, lpVerb=VERB, lpFile=str(python),
                lpParameters=subprocess.list2cmdline([str(Path(__file__).resolve()), listener.address, key]))
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            if not shell32.ShellExecuteExW(ctypes.byref(info)):  # 會等到使用者回應 UAC
                error = ctypes.get_last_error()
                if error == 1223:
                    _declined_at = time.monotonic()
                    raise AdminError("使用者拒絕了管理員授權，請勿重試，改問使用者要怎麼做")
                raise AdminError(f"無法啟動管理員小幫手：{ctypes.WinError(error)}")
            waiter.join(30)
            if not accepted:
                raise AdminError("管理員小幫手沒有回應")
            _conn = accepted[0]
        finally:
            listener.close()
        return "已取得管理員權限，直到 MCP server 關閉前都不需要再次授權"


def call(tool: str, args: dict):
    """請小幫手執行工具並回傳結果。"""
    global _conn
    with _lock:
        if _conn is None:
            raise AdminError("尚未取得管理員權限，請先呼叫 request_admin")
        try:
            _conn.send_bytes(json.dumps({"tool": tool, "args": args}).encode())
            reply = json.loads(_conn.recv_bytes())
        except (OSError, EOFError):
            _conn = None
            raise AdminError("管理員小幫手已結束，需要時請重新呼叫 request_admin")
    if "error" in reply:
        raise AdminError(reply["error"])
    return reply["result"]


def _helper(address: str, key: str) -> None:
    import server

    with Client(address, family="AF_PIPE", authkey=key.encode()) as conn:
        while True:
            try:
                message = json.loads(conn.recv_bytes())
            except (OSError, EOFError):
                return
            try:
                reply = {"result": server.ELEVATED_TOOLS[message["tool"]](**message["args"])}
            except Exception as e:
                reply = {"error": str(e) or type(e).__name__}
            conn.send_bytes(json.dumps(reply).encode())


if __name__ == "__main__":
    _helper(sys.argv[1], sys.argv[2])

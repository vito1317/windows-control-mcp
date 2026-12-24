"""自動更新（只用標準函式庫，必須能在第三方套件載入前執行）。

- start_background_update(): 背景 git fetch + fast-forward，新版於下次啟動生效。
- sync_dependencies(): requirements.txt 有變動時重新安裝套件。
設定環境變數 WINDOWS_CONTROL_AUTO_UPDATE=0 可停用。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAMP = Path(sys.prefix) / ".requirements.sha256"


def _log(msg: str) -> None:
    # stdout 是 MCP 通訊用的，訊息只能寫到 stderr
    print(f"[windows-control] {msg}", file=sys.stderr, flush=True)


def enabled() -> bool:
    return os.environ.get("WINDOWS_CONTROL_AUTO_UPDATE", "1").strip().lower() not in {"0", "false", "no", "off"}


def _run(cmd: list[str], timeout: float) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    p = subprocess.run(
        cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[-1000:] or f"exit code {p.returncode}")
    return p.stdout.strip()


def sync_dependencies() -> None:
    """requirements.txt 與上次成功安裝時不同才執行 pip。"""
    req = ROOT / "requirements.txt"
    # 忽略換行差異，避免 git 的 CRLF 轉換觸發重裝
    digest = hashlib.sha256(req.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if STAMP.exists() and STAMP.read_text().strip() == digest:
        return
    _log("安裝套件...")
    _run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(req)], 600)
    STAMP.write_text(digest)


def update() -> None:
    if not (ROOT / ".git").exists():
        return
    try:
        _run(["git", "rev-parse", "@{upstream}"], 10)
    except (RuntimeError, OSError):
        return  # 沒有 git 或沒有設定遠端分支
    if _run(["git", "status", "--porcelain", "--untracked-files=no"], 10):
        _log("有未提交的本機修改，略過自動更新")
        return
    before = _run(["git", "rev-parse", "HEAD"], 10)
    _run(["git", "fetch", "--quiet"], 60)
    _run(["git", "merge", "--ff-only", "--quiet", "@{upstream}"], 30)
    after = _run(["git", "rev-parse", "HEAD"], 10)
    if after != before:
        _log(f"已更新 {before[:7]} -> {after[:7]}，下次啟動生效")


def start_background_update() -> None:
    def work() -> None:
        try:
            update()
        except Exception as e:  # 更新失敗（離線等）不能影響 server
            _log(f"自動更新失敗：{e}")

    threading.Thread(target=work, name="auto-update", daemon=True).start()


def startup() -> None:
    """server 啟動時、載入第三方套件前呼叫。"""
    if not enabled():
        return
    try:
        sync_dependencies()
    except Exception as e:
        _log(f"安裝套件失敗，沿用現有版本：{e}")


if __name__ == "__main__":
    sync_dependencies()

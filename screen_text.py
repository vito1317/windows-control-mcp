"""讀取畫面文字：UI Automation（控制項，精準）與 Windows 內建 OCR（任何畫面）。"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile

sys.coinit_flags = 0  # COINIT_MULTITHREADED；必須在 import comtypes 前設定

import comtypes
import comtypes.client

_NAME, _TYPE, _RECT, _OFFSCREEN, _PASSWORD, _VALUE = 30005, 30003, 30001, 30022, 30019, 30045
_CJK = r"[\u3000-\u30ff\u3100-\u312f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]"

CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
    50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider", 50016: "Spinner",
    50017: "StatusBar", 50018: "Tab", 50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip",
    50023: "Tree", 50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
}


def read_controls(hwnd: int, limit: int) -> dict:
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    try:
        return _read_controls(hwnd, limit)
    finally:
        comtypes.CoUninitialize()


def _read_controls(hwnd: int, limit: int) -> dict:
    uia_module = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=uia_module.IUIAutomation)
    cache = uia.CreateCacheRequest()
    for prop in (_NAME, _TYPE, _RECT, _OFFSCREEN, _PASSWORD, _VALUE):
        cache.AddProperty(prop)
    found = uia.ElementFromHandle(hwnd).FindAllBuildCache(4, uia.ControlViewCondition, cache)
    items, total = [], 0
    for i in range(found.Length):
        el = found.GetElement(i)
        r = el.CachedBoundingRectangle
        if el.CachedIsOffscreen or r.right <= r.left or r.bottom <= r.top:
            continue
        name = (el.CachedName or "").strip()
        value = "" if el.CachedIsPassword else str(el.GetCachedPropertyValue(_VALUE) or "").strip()
        kind = CONTROL_TYPES.get(el.CachedControlType, "Other")
        if not name and not value and kind not in ("Edit", "Button", "CheckBox", "ComboBox"):
            continue
        total += 1
        if len(items) < limit:
            item = {"type": kind, "name": name[:500], "x": (r.left + r.right) // 2, "y": (r.top + r.bottom) // 2}
            if value and value != name:
                item["value"] = value[:2000]
            items.append(item)
    return {"total": total, "truncated": total > len(items), "elements": items}


_OCR_SCRIPT = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$asTask=([WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function Wait-Op($op,$type){$t=$asTask.MakeGenericMethod($type).Invoke($null,@($op));$t.Wait();$t.Result}
$file=Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync('@PATH@')) ([Windows.Storage.StorageFile])
$stream=Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder=Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap=Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if(-not $engine){throw 'Windows 沒有安裝 OCR 語言套件'}
$result=Wait-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$stream.Dispose()
$lines=@($result.Lines|%{
  $l=1e9;$t=1e9;$r=0;$b=0
  foreach($w in $_.Words){$q=$w.BoundingRect;$l=[Math]::Min($l,$q.X);$t=[Math]::Min($t,$q.Y);$r=[Math]::Max($r,$q.X+$q.Width);$b=[Math]::Max($b,$q.Y+$q.Height)}
  @{text=$_.Text;x=($l+$r)/2;y=($t+$b)/2}
})
ConvertTo-Json -Compress -InputObject @{language=$engine.RecognizerLanguage.LanguageTag;lines=$lines}
"""


def ocr(img, origin: tuple[int, int], run_ps) -> dict:
    """run_ps 為執行 PowerShell 的函式。回傳各行文字與其中心的螢幕座標。"""
    zoom = 2 if max(img.size) <= 2000 else 1  # 放大可提升小字辨識率
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        img.convert("RGB").resize((img.width * zoom, img.height * zoom)).save(path, compress_level=1)
        p = run_ps(_OCR_SCRIPT.replace("@PATH@", path.replace("'", "''")), 60)
    finally:
        os.remove(path)
    if p.returncode or not p.stdout.strip():
        raise RuntimeError(p.stderr.strip()[-500:] or "OCR 沒有輸出")
    data = json.loads(p.stdout)
    for line in data["lines"]:
        # OCR 會在每個中文字之間插入空格
        line["text"] = re.sub(rf"(?<={_CJK}) (?={_CJK})", "", line["text"])
        line["x"] = round(origin[0] + line["x"] / zoom)
        line["y"] = round(origin[1] + line["y"] / zoom)
    return data

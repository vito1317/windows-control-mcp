# Windows Control MCP

讓 MCP client 操作 Windows：截圖、讀取畫面文字、滑鼠、鍵盤、視窗、程序、剪貼簿與 PowerShell。

![操作特效示範](docs/demo.gif)

## 一鍵安裝

需要 Git 與 Python 3.10 以上。在 PowerShell 執行：

```powershell
git clone https://github.com/vito1317/windows-control-mcp.git "$HOME\windows-control-mcp"; powershell -ExecutionPolicy Bypass -File "$HOME\windows-control-mcp\install.ps1"
```

完成後會印出 MCP 設定 JSON，貼到你的 MCP client 即可。
### Codex CLI

安裝並直接註冊到 Codex（需先安裝 Codex CLI）：

```powershell
git clone https://github.com/vito1317/windows-control-mcp.git "$HOME\windows-control-mcp"; powershell -ExecutionPolicy Bypass -File "$HOME\windows-control-mcp\install.ps1" -Register codex
```

已經下載過的話，只要執行：

```powershell
powershell -ExecutionPolicy Bypass -File "$HOME\windows-control-mcp\install.ps1" -Register codex
```

### 其他 client

若 client 的命令列支援 `mcp add <name> -s user <command> <args>`，在指令最後加上 `-Register <cli 名稱>` 會自動註冊。

## 讀取畫面

- `read_window`：讀取視窗內的文字、按鈕、輸入框與座標，最快也最精準（不會讀出密碼欄位）。
- `ocr_screen`：用 Windows 內建 OCR 辨識畫面上的文字，適合讀不到控制項的程式。
- `screenshot`：直接擷取畫面給 AI 看。

## 操作特效

AI 操作時會顯示游標拖尾、點擊漣漪、捲動箭頭與按鍵提示。特效不會擋住點擊，也不會出現在截圖中；輸入文字時只顯示字數。
若要停用，在 MCP 設定的 `env` 加上 `"WINDOWS_CONTROL_EFFECTS": "0"`；想錄進影片則加上 `"WINDOWS_CONTROL_EFFECTS_CAPTURE": "1"`。

## 管理員權限：只需授權一次

需要操作以管理員身分執行的視窗時，AI 會呼叫 `request_admin`，跳出**一次** Windows 授權視窗。按「是」之後，直到 MCP server 關閉前都不會再跳。

- 授權後，滑鼠、鍵盤與視窗操作會自動使用管理員權限。
- `run_powershell` 與 `launch` 只有在 AI 指定 `admin=True` 時才會使用，平常仍是一般權限。
- 授權等於讓 AI 能以管理員身分控制整台電腦，不需要時請按「否」。

## 滑鼠或鍵盤沒有反應？

請 AI 執行 `diagnose` 工具，它會實際測試並指出原因。最常見的是**前景視窗以系統管理員身分執行**（例如工作管理員、部分安裝程式），Windows 會擋下一般權限程式的模擬輸入。解法：

- 切換到一般視窗再操作，或
- 讓 AI 呼叫 `request_admin`，授權一次即可。

螢幕鎖定、UAC 提示畫面、遠端桌面中斷連線，或透過 SSH / 服務啟動時，也無法控制。

## 自動更新

每次啟動時會在背景檢查本 repo，有新版就自動更新，**下次啟動生效**；`requirements.txt` 有變動時，也會在下次啟動時安裝套件。
離線、有未提交的本機修改，或本機分支與遠端分歧時，會保留現有版本。

若要停用，在 MCP 設定的 `env` 加上 `"WINDOWS_CONTROL_AUTO_UPDATE": "0"`。

## 安全提醒

自動更新會直接執行本 repo 的最新程式碼，請確保只有信任的人有推送權限。


`run_powershell`、`kill_process` 等工具能以你的帳號權限執行任何操作，server 本身沒有防護，請勿設為自動允許。

## 測試

```powershell
.\.venv\Scripts\python.exe test_server.py
```

測試時會短暫取得滑鼠與鍵盤焦點。

# Windows Control MCP

讓 MCP client 操作 Windows：截圖、滑鼠、鍵盤、視窗、程序、剪貼簿與 PowerShell。

## 一鍵安裝

需要 Git 與 Python 3.10 以上。在 PowerShell 執行（把 `<REPO_URL>` 換成本 repo 網址）：

```powershell
git clone <REPO_URL> "$HOME\windows-control-mcp"; powershell -ExecutionPolicy Bypass -File "$HOME\windows-control-mcp\install.ps1"
```

完成後會印出 MCP 設定 JSON，貼到你的 MCP client 即可。
若 client 的命令列支援 `mcp add <name> -s user <command> <args>`，在指令最後加上 `-Register <cli 名稱>` 會自動註冊。

## 安全提醒

`run_powershell`、`kill_process` 等工具能以你的帳號權限執行任何操作，server 本身沒有防護，請勿設為自動允許。

## 測試

```powershell
.\.venv\Scripts\python.exe test_server.py
```

測試時會短暫取得滑鼠與鍵盤焦點。

# Windows Control MCP 一鍵安裝：建立虛擬環境、安裝套件，並可選擇註冊到 MCP client。
#   .\install.ps1                    只安裝，並印出 MCP 設定 JSON
#   .\install.ps1 -Register codex    安裝並註冊到 Codex CLI
#   .\install.ps1 -Register <cli>    另外執行 <cli> mcp add 完成註冊
param([string]$Register)

$ErrorActionPreference = 'Stop'
$root   = $PSScriptRoot
$venvPy = Join-Path $root '.venv\Scripts\python.exe'
$server = Join-Path $root 'server.py'

function Test-Python([string]$Exe) {
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $false }
    & $Exe -c 'import sys; sys.exit(sys.version_info < (3, 10))'
    return $LASTEXITCODE -eq 0
}

if ($Register -and -not (Get-Command $Register -ErrorAction SilentlyContinue)) {
    throw "找不到指令：$Register"
}

if (-not (Test-Path $venvPy)) {
    $python = @('python', 'py') | Where-Object { Test-Python $_ } | Select-Object -First 1
    if (-not $python) { throw '需要 Python 3.10 以上，請先安裝：winget install Python.Python.3.13' }
    Write-Host '建立虛擬環境...'
    & $python -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw '建立虛擬環境失敗' }
}

Write-Host '安裝套件...'
& $venvPy (Join-Path $root 'updater.py')
if ($LASTEXITCODE -ne 0) { throw '安裝套件失敗' }

& $venvPy -c 'import sys; sys.path.insert(0, sys.argv[1]); import server' $root
if ($LASTEXITCODE -ne 0) { throw 'server.py 無法載入' }

if ($Register) {
    # Codex 沒有 -s 選項，且指令前必須有 --
    if ([IO.Path]::GetFileNameWithoutExtension($Register) -eq 'codex') {
        $mcpArgs = @('mcp', 'add', 'windows-control', '--', $venvPy, $server)
    } else {
        $mcpArgs = @('mcp', 'add', 'windows-control', '-s', 'user', $venvPy, $server)
    }
    & $Register @mcpArgs
    if ($LASTEXITCODE -ne 0) { throw '註冊失敗（若已註冊過 windows-control，請先移除再重試）' }
    Write-Host '安裝並註冊完成，請重新啟動 MCP client。' -ForegroundColor Green
} else {
    Write-Host '安裝完成。請把以下設定加入你的 MCP client：' -ForegroundColor Green
    @{ mcpServers = @{ 'windows-control' = @{ command = $venvPy; args = @($server) } } } | ConvertTo-Json -Depth 5
}

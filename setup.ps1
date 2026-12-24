# Windows Control MCP - one-line setup for a fresh PC.
#
#   irm https://raw.githubusercontent.com/vito1317/windows-control-mcp/main/setup.ps1 | iex
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/vito1317/windows-control-mcp/main/setup.ps1))) -Register codex
#
# Installs whatever is missing (Git, Python, and Codex CLI with -Register codex) for the
# current user, downloads or updates the project, then runs install.ps1.
#
# Keep this file ASCII-only and without a BOM: a BOM breaks "irm | iex", and Windows
# PowerShell 5.1 misreads non-ASCII text in BOM-less files.
param(
    [string]$Register,
    [string]$InstallDir = (Join-Path $HOME 'windows-control-mcp')
)

# Child scope, so running through iex leaves the caller's session settings alone.
& {
    param([string]$Register, [string]$InstallDir)
    $ErrorActionPreference = 'Stop'
    $repo = 'https://github.com/vito1317/windows-control-mcp.git'

    function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }

    function Update-SessionPath {
        $parts = @([Environment]::GetEnvironmentVariable('Path', 'Machine'),
                   [Environment]::GetEnvironmentVariable('Path', 'User'), $env:Path) -join ';' -split ';'
        $env:Path = ($parts | Where-Object { $_ } | Select-Object -Unique) -join ';'
    }

    function Test-Command([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

    function Test-Python {
        foreach ($exe in 'python', 'py') {
            if (Test-Command $exe) {
                # The Microsoft Store placeholder also answers to "python", so really run it.
                $ErrorActionPreference = 'Continue'
                $null = & $exe -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>$null
                if ($LASTEXITCODE -eq 0) { return $true }
            }
        }
        return $false
    }

    function Install-Tool([string]$Name, [string]$Id, [string]$Url, [scriptblock]$Test) {
        if (& $Test) { Write-Step "$Name is already installed"; return }
        if (-not (Test-Command 'winget')) {
            throw "$Name is missing and winget is not available. Install $Name from $Url (or 'App Installer' from the Microsoft Store), then run this again."
        }
        Write-Step "Installing $Name"
        $common = @('install', '--id', $Id, '-e', '--source', 'winget', '--silent', '--disable-interactivity',
                    '--accept-package-agreements', '--accept-source-agreements')
        # Per-user first (no UAC prompt); fall back to the package default.
        foreach ($scope in @('--scope', 'user'), @()) {
            & winget @common @scope | Out-Host
            Update-SessionPath
            if (& $Test) { return }
        }
        throw "$Name could not be installed. Install it from $Url, open a new PowerShell window, then run this again."
    }

    if ($env:OS -ne 'Windows_NT') { throw 'This tool only works on Windows.' }
    Update-SessionPath

    if ($Register -and $Register -ne 'codex' -and -not (Test-Command $Register)) {
        throw "Command not found: $Register. Install that client first, or leave out -Register."
    }

    Install-Tool 'Git' 'Git.Git' 'https://git-scm.com/download/win' { Test-Command 'git' }
    Install-Tool 'Python' 'Python.Python.3.13' 'https://www.python.org/downloads/' { Test-Python }
    if ($Register -eq 'codex') {
        Install-Tool 'Codex CLI' 'OpenAI.Codex' 'https://github.com/openai/codex' { Test-Command 'codex' }
    }

    if (Test-Path (Join-Path $InstallDir '.git')) {
        Write-Step "Updating $InstallDir"
        & git -C $InstallDir pull --ff-only --quiet
        if ($LASTEXITCODE -ne 0) { Write-Warning 'Could not update; continuing with the version already downloaded.' }
    } elseif ((Test-Path $InstallDir) -and (Get-ChildItem $InstallDir -Force | Select-Object -First 1)) {
        throw "$InstallDir already exists and is not a copy of this project. Move it away or pass -InstallDir."
    } else {
        Write-Step "Downloading to $InstallDir"
        & git clone --quiet $repo $InstallDir
        if ($LASTEXITCODE -ne 0) { throw 'Download failed. Check your internet connection and run this again.' }
    }

    Write-Step 'Setting up the MCP server'
    $installArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $InstallDir 'install.ps1'))
    if ($Register) { $installArgs += @('-Register', $Register) }
    & powershell.exe @installArgs
    if ($LASTEXITCODE -ne 0) { throw 'Setup failed. See the message above.' }

    Write-Host ''
    Write-Host 'All done.' -ForegroundColor Green
    if ($Register -eq 'codex') { Write-Host "If you have not signed in to Codex yet, run: codex login" }
} -Register $Register -InstallDir $InstallDir

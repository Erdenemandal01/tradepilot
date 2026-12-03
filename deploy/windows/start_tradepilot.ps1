# Starts the TradePilot web app on 127.0.0.1:8000 from this repository and keeps it running.
#
# Behind Tailscale Funnel (docs/DEPLOY.md): the site is served over HTTPS by Tailscale, so the
# session cookie is marked Secure, and the login brake reads the visitor's address from the
# X-Forwarded-For header that Tailscale adds (only for requests that come from 127.0.0.1).
#
# Output goes to data\logs\tradepilot-YYYYMMDD.log. If the server stops, it is started again after
# a short pause (a growing one when it keeps stopping right away). Stop it with Ctrl+C in its window,
# or by ending the scheduled task (install_autostart.ps1 -Uninstall removes the task).
#
# Usage:   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\start_tradepilot.ps1
#          add -Once to run the server one time without restarts.
# Secrets stay in .env in the repository folder (read by the app itself); nothing secret is set here.

param(
    [switch]$Once,
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Python = Join-Path $Repo '.venv\Scripts\python.exe'
$LogDir = Join-Path $Repo 'data\logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Log([string]$Text) {
    $log = Join-Path $LogDir ('tradepilot-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
    $line = '{0} [start] {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss UTC'), $Text
    Add-Content -Path $log -Value $line -Encoding UTF8
}

if (-not (Test-Path $Python)) {
    Write-Log "no Python at $Python (create the .venv first: README)"
    exit 1
}

# The settings for serving behind Tailscale Funnel. Values in .env are overridden by these.
$env:TRADEPILOT_COOKIE_SECURE = 'true'
$env:TRADEPILOT_TRUST_PROXY_HEADERS = 'true'
$env:PYTHONUNBUFFERED = '1'

Set-Location $Repo  # the app reads .env and writes data\ relative to this folder
$pause = 10
while ($true) {
    $busy = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($busy) {
        Write-Log "port $Port is already in use (another copy running?); not starting a second one"
        exit 0
    }
    $log = Join-Path $LogDir ('tradepilot-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
    Write-Log "starting uvicorn on 127.0.0.1:$Port"
    $began = Get-Date
    # cmd.exe does the redirection: PowerShell 5.1 would wrap every stderr line of a native program.
    # --no-proxy-headers: uvicorn would otherwise replace the peer address with the X-Forwarded-For
    # entry itself; the app's own TRADEPILOT_TRUST_PROXY_HEADERS rule (tested) decides that instead.
    & cmd.exe /c "`"$Python`" -m uvicorn backend.app.main:app --host 127.0.0.1 --port $Port --no-proxy-headers >> `"$log`" 2>&1"
    $code = $LASTEXITCODE
    Write-Log "uvicorn stopped with exit code $code"
    if ($Once) { exit $code }
    if (((Get-Date) - $began).TotalSeconds -gt 600) { $pause = 10 } else { $pause = [Math]::Min($pause * 2, 300) }
    Write-Log "restarting in $pause s"
    Start-Sleep -Seconds $pause
}

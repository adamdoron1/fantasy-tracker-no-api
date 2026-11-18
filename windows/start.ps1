# Starts Fantasy Tracker and opens it in Chrome. Run by "Start Fantasy Tracker.bat" (the desktop icon).
# -NoBrowser: start without opening Chrome (the log-in shortcut). ASCII only (see common.ps1).
param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
trap { Fail "Unexpected error: $_" }  # keep the window open so it can be read
$Host.UI.RawUI.WindowTitle = 'Fantasy Tracker'
$App = Split-Path -Parent $PSScriptRoot

function Open-App {
    if ($NoBrowser) { return }
    $chrome = Find-Chrome
    if ($chrome) { Start-Process $chrome $AppUrl } else { Start-Process $AppUrl }
}

if (Test-AppUp) {
    Write-Host 'Fantasy Tracker is already running; opening it in Chrome.'
    Open-App
    Start-Sleep -Seconds 3
    exit 0
}
if (Get-NetTCPConnection -LocalPort 8300 -State Listen -ErrorAction SilentlyContinue) {
    Fail 'Something else is using the app''s port (8300). Restart the computer and try again.'
}
$uv = Find-Uv
if (-not $uv) { Fail 'uv is missing. Run "Install Fantasy Tracker" again.' }

$env:FTNA_HOST = '127.0.0.1'          # this computer only (no firewall question)
$env:FTNA_ACCESS_LOG = '0'            # no line per request in this window
$env:UV_PYTHON_PREFERENCE = 'only-managed'

Write-Host ''
Write-Host '  FANTASY TRACKER' -ForegroundColor Green
Write-Host '  Starting... (the first start after installing can take a minute)'
$proc = Start-Process -FilePath $uv -ArgumentList 'run', '--frozen', 'ftna' -WorkingDirectory $App -NoNewWindow -PassThru
$deadline = (Get-Date).AddMinutes(3)
while (-not (Test-AppUp)) {
    if ($proc.HasExited) { Fail 'Fantasy Tracker stopped while starting (see the messages above).' }
    if ((Get-Date) -gt $deadline) { Fail 'Fantasy Tracker did not start within 3 minutes (see the messages above).' }
    Start-Sleep -Seconds 1
}
Open-App
Write-Host ''
Write-Host "  Running at $AppUrl" -ForegroundColor Green
Write-Host '  Keep this window open (you can minimize it). Closing it stops Fantasy Tracker,'
Write-Host '  including lineup watchers and auto-bench.'
Write-Host ''
$proc.WaitForExit()
Fail 'Fantasy Tracker stopped (see the messages above).'

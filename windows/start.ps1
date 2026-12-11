# Starts Fantasy Tracker and opens it in Chrome. Run by "Start Fantasy Tracker.bat" (the desktop icon).
# -NoBrowser: start without opening Chrome (the log-in shortcut).
# It listens on the local network too (a phone on the same Wi-Fi); Windows asks once about the firewall.
# ASCII only (see common.ps1).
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

function Show-PhoneUrls {
    try { Write-PhoneUrls } catch { Write-Host "  On your phone: couldn't list this computer's addresses ($_); see ipconfig." -ForegroundColor Yellow }
}

function Write-PhoneUrls {
    # This computer's addresses on its networks (the adapters with a router), as a phone would type them.
    $ips = @(Get-NetIPConfiguration -ErrorAction SilentlyContinue |
        Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
        ForEach-Object { $_.IPv4Address.IPAddress })
    if (-not $ips) {
        Write-Host '  On your phone: no network address found (is this computer on Wi-Fi or a cable?)' -ForegroundColor Yellow
        return
    }
    foreach ($ip in $ips) { Write-Host "  On your phone (same Wi-Fi): http://${ip}:8300" -ForegroundColor Green }
    $public = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.NetworkCategory -eq 'Public' })
    if ($public) {
        Write-Host '  This network is set to Public in Windows, which blocks phones. If the phone cannot open it:' -ForegroundColor Yellow
        Write-Host '  Settings > Network & internet > (your Wi-Fi) > Network profile type: Private.' -ForegroundColor Yellow
    }
    Write-Host '  If Windows asked about the firewall, it must be allowed on Private networks.'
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

$env:FTNA_HOST = '0.0.0.0'            # this computer and the local network (the phone)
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
Show-PhoneUrls
Write-Host '  Keep this window open (you can minimize it). Closing it stops Fantasy Tracker,'
Write-Host '  including lineup watchers and auto-bench.'
Write-Host ''
$proc.WaitForExit()
Fail 'Fantasy Tracker stopped (see the messages above).'

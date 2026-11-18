# Installs (or updates) Fantasy Tracker for this Windows user. Run by "Install Fantasy Tracker.bat".
# Copies the app to %LOCALAPPDATA%\FantasyTracker (an update keeps its data folder), installs uv,
# which brings its own Python and the app's packages, makes the desktop icon, and walks through
# loading the Chrome extension. Needs no admin rights. ASCII only (see common.ps1).
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
trap { Fail "Unexpected error: $_" }  # keep the window open so it can be read
$Host.UI.RawUI.WindowTitle = 'Fantasy Tracker - install'

$Source = Split-Path -Parent $PSScriptRoot
$Target = Join-Path $env:LOCALAPPDATA 'FantasyTracker'
$Steps = 6

function Step($n, $text) {
    Write-Host ''
    Write-Host "[$n/$Steps] $text" -ForegroundColor Cyan
}

Write-Host ''
Write-Host '  FANTASY TRACKER - INSTALL' -ForegroundColor Green
Write-Host '  This takes a few minutes. Keep this window open until it says it is done.'

# --- 1. Chrome ---------------------------------------------------------------------------
Step 1 'Looking for Google Chrome'
$chrome = Find-Chrome
if (-not $chrome) {
    Start-Process 'https://www.google.com/chrome/'
    Fail ('Google Chrome is not installed. The Chrome download page just opened: install Chrome, ' +
          'sign in to Yahoo in it, then double-click "Install Fantasy Tracker" again.')
}
Write-Host "  Found: $chrome"

# --- 2. Copy the app ---------------------------------------------------------------------
Step 2 "Copying the app to $Target"
# A running copy holds its files open: stop it first.
$listening = Get-NetTCPConnection -LocalPort 8300 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $listening) {
    Write-Host '  Stopping the running Fantasy Tracker first...'
    Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
}
if ($listening) { Start-Sleep -Seconds 2 }
if ((Resolve-Path $Source).Path.TrimEnd('\') -ne $Target.TrimEnd('\')) {
    # /E copies everything; the data folder (your leagues, watchers, settings) and .venv are never touched.
    robocopy $Source $Target /E /XD data .venv /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "Copying the files to $Target failed (robocopy code $LASTEXITCODE)." }
}
# Files from a downloaded zip are marked as "from the internet"; clear that so Windows doesn't block them.
Get-ChildItem $Target -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notlike '*\.venv\*' -and $_.FullName -notlike '*\data\*' } |
    Unblock-File -ErrorAction SilentlyContinue
Write-Host '  Done.'

# --- 3. uv ----------------------------------------------------------------------------
Step 3 'Installing uv (it runs the app and brings its own Python)'
$uv = Find-Uv
if (-not $uv) {
    try {
        powershell -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/install.ps1 | iex'
    } catch {
        Fail "Installing uv failed: $_  Check the internet connection and run the install again."
    }
    $uv = Find-Uv
    if (-not $uv) { Fail 'uv was installed but can not be found. Restart the computer and run the install again.' }
} else {
    Write-Host "  Already installed: $uv"
}

# --- 4. Python and the app's packages ---------------------------------------------------
Step 4 'Downloading Python and the app''s packages (the first time this takes a few minutes)'
$env:UV_PYTHON_PREFERENCE = 'only-managed'  # uv's own Python, never whatever else is on the computer
Push-Location $Target
try {
    Set-Content -Path '.python-version' -Value '3.13' -Encoding ascii
    & $uv sync --frozen
    if ($LASTEXITCODE -ne 0) { Fail 'Installing the packages failed (see the messages above). Check the internet connection and run the install again.' }
    Write-Host '  Preparing the app (makes the first start faster)...'
    & $uv run --frozen python -c "import ftna.services"
    if ($LASTEXITCODE -ne 0) { Fail 'The app could not load (see the messages above).' }
} finally {
    Pop-Location
}
Write-Host '  Done.'

# --- 5. Shortcuts -------------------------------------------------------------------------
Step 5 'Adding the "Fantasy Tracker" icon to the desktop and the Start menu'
$shell = New-Object -ComObject WScript.Shell
$startBat = Join-Path $Target 'Start Fantasy Tracker.bat'
$icon = Join-Path $Target 'windows\icon.ico'
function New-Shortcut($path, $arguments, $windowStyle) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $startBat
    $s.Arguments = $arguments
    $s.WorkingDirectory = $Target
    $s.WindowStyle = $windowStyle  # 1 normal, 7 minimized
    if (Test-Path $icon) { $s.IconLocation = $icon }
    $s.Description = 'Start Fantasy Tracker'
    $s.Save()
}
New-Shortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Fantasy Tracker.lnk') '' 1
New-Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'Fantasy Tracker.lnk') '' 1
$startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'Fantasy Tracker.lnk'
Write-Host ''
Write-Host '  Lineup watchers and auto-bench only work while Fantasy Tracker is running.'
$auto = Read-Host '  Start it automatically (minimized, without opening Chrome) when you log in to Windows? Type y or n, then Enter'
if ($auto -match '^[yY]') {
    New-Shortcut $startup '-NoBrowser' 7
    Write-Host '  It will start when you log in.'
} elseif (Test-Path $startup) {
    Remove-Item $startup
}

# --- 6. Chrome extension ------------------------------------------------------------------
Step 6 'Adding the Chrome extension (you do this part, it takes a minute)'
$extension = Join-Path $Target 'extension'
Set-Clipboard -Value $extension
Write-Host ''
Write-Host '  Chrome is opening on its Extensions page. Use the Chrome window where you are signed in to Yahoo.'
Write-Host '  (If the page does not open, type  chrome://extensions  in Chrome''s address bar and press Enter.)'
Write-Host ''
Write-Host '  ALREADY ADDED IT BEFORE (updating)? Just click the round reload arrow on the' -ForegroundColor Yellow
Write-Host '  "Fantasy tracker - Yahoo reader" card, and you''re done with this step.' -ForegroundColor Yellow
Write-Host ''
Write-Host '  FIRST TIME:' -ForegroundColor Yellow
Write-Host '   1. Turn on "Developer mode" (the switch at the top right of the page).'
Write-Host '   2. Click "Load unpacked" (top left).'
Write-Host '   3. A folder window opens. Click its address bar at the top, press Ctrl+V'
Write-Host '      (the folder is already copied for you), press Enter, then click "Select Folder".'
Write-Host "      The folder is: $extension"
Write-Host '   4. "Fantasy tracker - Yahoo reader" now shows on the page. That''s it.'
Write-Host ''
Start-Process $chrome 'chrome://extensions'
Read-Host '  Press Enter here when you''re done'

Write-Host ''
Write-Host '  ALL DONE.' -ForegroundColor Green
Write-Host '  To use Fantasy Tracker, double-click "Fantasy Tracker" on the desktop.'
Write-Host '  First time in the app: click "Refresh NBA data", then "Refresh from Yahoo".'
Write-Host ''
$now = Read-Host '  Start it now? Type y or n, then Enter'
if ($now -match '^[yY]') { Start-Process $startBat -WorkingDirectory $Target }

# Shared by install.ps1 and start.ps1. ASCII only: Windows PowerShell 5.1 misreads UTF-8 without a BOM.

$AppUrl = 'http://localhost:8300'
$ApiTest = 'http://127.0.0.1:8300/api/leagues'

function Find-Chrome {
    $paths = @(
        (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
        (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
    )
    foreach ($p in $paths) { if ($p -and (Test-Path $p)) { return $p } }
    $reg = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe'
    foreach ($key in @($reg, $reg.Replace('HKLM:', 'HKCU:'))) {
        try {
            $p = (Get-ItemProperty $key -ErrorAction Stop).'(default)'
            if ($p -and (Test-Path $p)) { return $p }
        } catch { }
    }
    return $null
}

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @((Join-Path $env:USERPROFILE '.local\bin\uv.exe'), (Join-Path $env:USERPROFILE '.cargo\bin\uv.exe'))) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

function Test-AppUp {
    try {
        Invoke-WebRequest $ApiTest -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Fail($text) {
    Write-Host ''
    Write-Host "PROBLEM: $text" -ForegroundColor Red
    Write-Host 'If you can not fix it, take a screenshot of this window and send it to whoever gave you the app.'
    Write-Host ''
    Read-Host 'Press Enter to close'
    exit 1
}

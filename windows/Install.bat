@echo off
rem Zip root: "Install Fantasy Tracker.bat". Opened straight from inside the zip, Windows copies only
rem this file to a temp folder, so the app folder next to it is missing: ask to extract first.
title Fantasy Tracker - install
cd /d "%~dp0"
if not exist "%~dp0app\windows\install.ps1" (
  echo.
  echo   Please extract the zip first:
  echo   right-click the zip file, choose "Extract All...", click "Extract",
  echo   then double-click "Install Fantasy Tracker" in the folder that opens.
  echo.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\windows\install.ps1"

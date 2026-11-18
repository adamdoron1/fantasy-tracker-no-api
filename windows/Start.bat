@echo off
rem App root: "Start Fantasy Tracker.bat", what the desktop icon runs.
title Fantasy Tracker
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\start.ps1" %*

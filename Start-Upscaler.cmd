@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
title Anitrick Upscaler - Ctrl+C to stop
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Python environment not found: .venv\Scripts\python.exe
  echo See docs\upscaling.md for setup instructions.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -u "%~dp0scripts\run_upscaler_web.py" %*
if errorlevel 1 pause

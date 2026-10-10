@echo off
setlocal
chcp 65001 >nul
title AniTrack - Upload to NAS
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0upload-nas.ps1" %*
set "upload_exit=%errorlevel%"
echo.
if not "%upload_exit%"=="0" echo Upload failed. Check the message above.
if "%~1"=="" pause
exit /b %upload_exit%

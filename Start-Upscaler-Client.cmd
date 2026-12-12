@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "%~dp0Anitrick-Upscaler-Client.exe" (
    start "" "%~dp0Anitrick-Upscaler-Client.exe"
    exit /b
)
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\run_upscaler_client.pyw"
    exit /b
)
echo 请先生成 Anitrick-Upscaler-Client.exe，或安装 Python 和 upscaler/requirements-client.txt。
pause

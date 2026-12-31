@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [ERROR] Python virtual environment .venv not found.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m pro2_driver --cli %*
pause

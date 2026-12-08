@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
py -3 --version >nul 2>&1
if not errorlevel 1 (
    py -3 bus.py
) else (
    python --version >nul 2>&1
    if errorlevel 1 (
        echo Python 3 is required. No files have been changed.
    ) else (
        python bus.py
    )
)
pause

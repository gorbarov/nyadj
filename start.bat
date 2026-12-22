@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\activate.bat" (
    echo Сначала запусти install.bat!
    pause
    exit /b 1
)

call .venv\Scripts\activate.bat
python run.py
pause

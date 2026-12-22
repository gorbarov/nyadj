@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\activate.bat" (
    echo Сначала запусти install.bat!
    pause
    exit /b 1
)

call .venv\Scripts\activate.bat
echo ============================================================
echo   Загрузка, выравнивание громкости и разметка припевов
echo   (Убедись, что на компе включён VPN для YouTube!)
echo   Можно прервать Ctrl+C в любой момент — прогресс сохраняется.
echo ============================================================
echo.
python tools/prepare_library.py --workers 3
pause

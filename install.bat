@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Установка «Включи Би-2» (Новогодний Автодиджей)
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ОШИБКА] Python не найден! Установи Python 3.10+ с https://www.python.org/downloads/
    echo (Не забудь поставить галочку "Add Python to PATH" при установке!)
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [1/3] Создаю виртуальное окружение Python...
    python -m venv .venv
)

echo [2/3] Устанавливаю зависимости (FastAPI, yt-dlp, segno)...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
pip install -r requirements.txt

echo [3/3] Проверяю ffmpeg...
where ffmpeg >nul 2>nul
if errorlevel 1 (
    if not exist "bin\ffmpeg.exe" (
        echo ffmpeg не найден в PATH — пробую установить через winget...
        winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
        echo.
        echo ВАЖНО: после установки ffmpeg закрой это окно и открой новое (чтобы обновился PATH).
    )
) else (
    echo ffmpeg найден! Всё готово.
)

echo.
echo ============================================================
echo   Установка завершена!
echo   Дальше:
echo     1. Запусти prepare_music.bat  (скачает и выровняет плейлист)
echo     2. Запусти start.bat          (поднимет сервер и откроет браузер)
echo ============================================================
pause

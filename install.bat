@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo   Установка NY AutoDJ - Новогодний Автодиджей
echo ============================================================
echo.

set "PYCMD="
python --version >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if not defined PYCMD (
    py -3 --version >nul 2>nul
    if not errorlevel 1 set "PYCMD=py -3"
)

if not defined PYCMD goto :no_python

echo Найден Python:
%PYCMD% --version
echo.

if exist ".venv\Scripts\python.exe" goto :venv_ok
echo [1/3] Создаю виртуальное окружение .venv ...
%PYCMD% -m venv .venv
if errorlevel 1 goto :venv_fail

:venv_ok
echo [2/3] Устанавливаю зависимости FastAPI, uvicorn, httpx, yt-dlp, segno ...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_fail

echo.
echo [3/3] Проверяю ffmpeg ...
where ffmpeg >nul 2>nul
if not errorlevel 1 goto :ffmpeg_ok
if exist "bin\ffmpeg.exe" goto :ffmpeg_ok

echo ffmpeg не найден в PATH. Пробую установить через winget ...
where winget >nul 2>nul
if errorlevel 1 goto :ffmpeg_skip
winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
echo Если ffmpeg установился, перезапусти окно перед скачиванием новых треков.
goto :done

:ffmpeg_skip
echo [ИНФО] ffmpeg не установлен - для офлайн-проигрывания готовой базы он НЕ обязателен.
goto :done

:ffmpeg_ok
echo ffmpeg найден!

:done
echo.
echo ============================================================
echo   Установка завершена успешно!
echo   Теперь просто запускай start.bat
echo ============================================================
pause
exit /b 0

:no_python
echo [ОШИБКА] Python 3.10+ не найден!
echo Скачай с https://www.python.org/downloads/
echo При установке ОБЯЗАТЕЛЬНО поставь галочку "Add python.exe to PATH".
echo.
pause
exit /b 1

:venv_fail
echo [ОШИБКА] Не удалось создать виртуальное окружение .venv
pause
exit /b 1

:pip_fail
echo [ОШИБКА] Не удалось установить Python-библиотеки. Проверь интернет.
pause
exit /b 1

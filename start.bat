@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Шенсю — летописец чата

if not exist ".venv\Scripts\python.exe" (
    echo Нет окружения. Один раз запусти run.bat — он всё поставит.
    pause
    exit /b 1
)

if not exist ".env" (
    echo Нет файла .env — впиши туда BOT_TOKEN от @BotFather.
    pause
    exit /b 1
)

set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

:loop
".venv\Scripts\python.exe" bot.py
echo.
echo Бот остановился. Перезапуск через 5 секунд, Ctrl+C — выход.
timeout /t 5 >nul
goto loop

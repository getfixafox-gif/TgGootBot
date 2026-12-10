@echo off
chcp 65001 >nul
setlocal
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

rem --- Ollama: если не отвечает, поднимаем сами ---
curl.exe -s -m 3 http://127.0.0.1:11434/api/tags >nul 2>&1
if not errorlevel 1 goto ollama_ok

echo Ollama молчит, поднимаю...
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
    start "" /min "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve
) else (
    start "" /min ollama serve
)

set WAIT=0
:wait_ollama
timeout /t 2 >nul
curl.exe -s -m 2 http://127.0.0.1:11434/api/tags >nul 2>&1
if not errorlevel 1 goto ollama_ok
set /a WAIT+=1
if %WAIT% lss 15 goto wait_ollama
echo [!] Ollama не поднялась за 30 секунд. Бот запустится, но фанфики не выйдут.

:ollama_ok
:loop
".venv\Scripts\python.exe" bot.py
echo.
echo Бот остановился. Перезапуск через 5 секунд, Ctrl+C — выход.
timeout /t 5 >nul
goto loop

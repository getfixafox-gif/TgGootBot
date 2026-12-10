@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Первый запуск: создаю окружение и ставлю зависимости...
    py -3 -m venv .venv 2>nul
    if not exist ".venv\Scripts\python.exe" python -m venv .venv
    if not exist ".venv\Scripts\python.exe" goto :err
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :err
)

if not exist ".env" (
    copy /y ".env.example" ".env" >nul
    echo.
    echo [!] Создан файл .env — впиши туда BOT_TOKEN от @BotFather.
    echo     Сейчас открою его в блокноте.
    notepad ".env"
    pause
    exit /b 0
)

echo [2/3] Проверяю Ollama...
curl.exe -s -m 3 http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    echo.
    echo [!] Ollama не отвечает. Запусти приложение Ollama и повтори,
    echo     либо выполни в отдельном окне: ollama serve
    echo.
)

echo [3/3] Запускаю Шенсю...
".venv\Scripts\python.exe" bot.py
if errorlevel 1 (
    echo.
    echo Бот упал. Смотри ошибку выше.
    pause
)
exit /b 0

:err
echo.
echo Не удалось поставить зависимости. Проверь, что установлен Python 3.11+.
pause
exit /b 1

@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist venv (
  python -m venv venv
  venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env (
  copy .env.example .env
  echo Впишите токены в файл .env и запустите start.bat ещё раз.
  notepad .env
  pause
  exit /b
)
:loop
venv\Scripts\python bot.py
echo Бот остановился, перезапуск через 10 секунд...
timeout /t 10 >nul
goto loop

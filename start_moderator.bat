@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск парсера и Telegram-бота предмодерации...
python run_moderator.py --with-pipeline
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск полного автопилота (парсинг, рерайт, публикация по расписанию)...
echo Остановить: Ctrl+C
python run_pipeline.py --loop --auto-publish
pause

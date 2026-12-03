@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск парсера и сборки готовых постов по Казани...
python run_pipeline.py --once --city kazan --auto-publish
if exist "ready_posts\preview.html" (
    echo Открываю ready_posts\preview.html для проверки...
    start "" "ready_posts\preview.html"
)
pause

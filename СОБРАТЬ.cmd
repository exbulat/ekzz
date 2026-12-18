@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Модуль 7 - Сборка для сдачи
cd /d "%~dp0" || exit /b 1
if not exist "_tools\runtime\python.exe" goto :missing
if not exist "_tools\build.py" goto :missing
if not exist "_tools\project.zip" goto :missing
"_tools\runtime\python.exe" -I -B -X utf8 "_tools\build.py" %*
if errorlevel 1 goto :failure
exit /b 0

:missing
echo Извлеките весь архив. Папка _tools должна находиться рядом с кнопкой сборки.
:failure
echo.
echo Сборка остановлена. Исправьте ошибку выше и повторите запуск.
pause
exit /b 1

@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 手机填空助手 - 只识别不点击
if not exist ".venv\Scripts\python.exe" (
    echo 请先双击“安装依赖.cmd”。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" phone_cloze_fast.py inspect --solve %*
echo.
pause

@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 手机填空助手 - 只识别不点击
if not exist ".venv\Scripts\python.exe" (
    echo 未找到运行环境，请回到上一层文件夹双击“开始答题.cmd”。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" phone_cloze_fast.py inspect --solve %*
echo.
pause

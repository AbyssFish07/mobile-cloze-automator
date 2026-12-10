@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 听力随身练 - GKD 快照测试
if not exist ".venv\Scripts\python.exe" (
    echo 未找到运行环境，请回到上一层文件夹双击“开始答题.cmd”。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "%~dp0phone_cloze_agent.py" snapshot "%~dp0samples\wechat_gkd_snapshot.zip"
echo.
pause

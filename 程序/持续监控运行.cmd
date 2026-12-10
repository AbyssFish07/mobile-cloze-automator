@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 听力随身练 - 调试入口（自动续跑）
if not exist ".venv\Scripts\python.exe" (
  echo 未找到运行环境，请回到上一层文件夹双击“开始答题.cmd”。
  pause
  exit /b 1
)
echo 本入口与上层“开始答题.cmd”相同：按 config.json 的套题范围和目标轮次运行。
echo.
".venv\Scripts\python.exe" "持续监控.py"
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 未找到 .venv，请先运行“安装依赖.cmd”。
  pause
  exit /b 1
)
echo 正在启动自动续跑守护，异常会自动回到微信继续...
".venv\Scripts\python.exe" "持续监控.py"
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
start "" /b ".venv\Scripts\pythonw.exe" "进度看板.py"
timeout /t 2 >nul
start "" "http://127.0.0.1:8765/"
exit

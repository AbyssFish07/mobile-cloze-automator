@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo 未找到运行环境，请回到上一层文件夹双击“开始答题.cmd”。
    pause
    exit /b 1
)
start "" /b ".venv\Scripts\pythonw.exe" "进度看板.py"
ping -n 3 127.0.0.1 >nul
start "" "http://127.0.0.1:8765/"
exit

@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 手机填空助手 - 无模型模式
if not exist ".venv\Scripts\python.exe" (
    echo 未找到运行环境，请回到上一层文件夹双击“开始答题.cmd”。
    pause
    exit /b 1
)
echo 本模式不调用 Ollama；选词题通过提交反馈恢复，键盘题通过页面标准答案回填。
".venv\Scripts\python.exe" phone_cloze_fast.py set --no-model --keyboard-mode reveal %*
echo.
pause

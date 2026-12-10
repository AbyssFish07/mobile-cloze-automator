@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 听力随身练 - 强化练习自动答题

rem 首次使用，或依赖不完整时，自动完成安装
set "NEED_INSTALL=0"
if not exist "程序\.venv\Scripts\python.exe" set "NEED_INSTALL=1"
if "%NEED_INSTALL%"=="0" (
    "程序\.venv\Scripts\python.exe" -c "import uiautomator2, requests" >nul 2>nul
    if errorlevel 1 set "NEED_INSTALL=1"
)
if "%NEED_INSTALL%"=="1" (
    echo 第一次运行，正在自动安装运行环境，需要联网，请稍候...
    echo.
    call "程序\安装依赖.cmd" auto
    if errorlevel 1 goto install_failed
    echo.
)

rem 自动弹出进度看板，随后开始 15 套 x 3 轮的答题任务
start "" "程序\.venv\Scripts\pythonw.exe" "程序\进度看板.py"
ping -n 2 127.0.0.1 >nul

echo 正在连接手机并自动答题，期间请不要操作手机。
echo 进度看板已在浏览器打开；全部完成后本窗口会给出提示。
echo.
"程序\.venv\Scripts\python.exe" "程序\持续监控.py" --sets 1-15 --target-rounds 3
set "RUN_EXIT=%ERRORLEVEL%"

echo.
if "%RUN_EXIT%"=="0" (
    echo 全部 15 套、每套 3 轮已完成，可以关闭本窗口。
) else if "%RUN_EXIT%"=="3" (
    echo 手机没有连接好，请按上方提示检查数据线和 USB 调试后，重新双击“开始答题.cmd”。
) else (
    echo 任务已停止（代码 %RUN_EXIT%），进度已保存；可直接重新双击“开始答题.cmd”继续。
)
echo.
echo 按任意键关闭本窗口 . . .
pause >nul
exit /b %RUN_EXIT%

:install_failed
echo.
echo 运行环境没有安装成功，请检查网络后重新双击“开始答题.cmd”。
pause
exit /b 1

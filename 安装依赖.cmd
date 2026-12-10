@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 手机填空助手 - 安装依赖
set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_CONFIG_FILE="

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_LAUNCHER=py -3"
) else (
    set "PYTHON_LAUNCHER=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo 正在创建 Python 虚拟环境...
    %PYTHON_LAUNCHER% -m venv .venv
    if errorlevel 1 goto error
)

echo 正在把 pip 用户默认源设置为清华镜像...
".venv\Scripts\python.exe" -m pip config --user set global.index-url "%PIP_INDEX_URL%"
if errorlevel 1 goto error

echo 正在通过清华镜像安装 uiautomator2 和 requests...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --index-url "%PIP_INDEX_URL%" -r requirements.txt
if errorlevel 1 goto error

if not exist ".tools\platform-tools\adb.exe" (
    echo 正在准备 ADB...
    powershell -NoProfile -ExecutionPolicy Bypass -File ".\setup_adb.ps1"
    if errorlevel 1 goto error
)

echo.
echo 安装完成。不需要运行 python -m uiautomator2 init。
echo 首次连接手机时，程序会自动推送并启动核心 u2 服务。
echo 请保持 USB 调试已授权，然后双击“开始整套答题.cmd”。
echo.
pause
exit /b 0

:error
echo.
echo 安装失败。请确认已安装 64 位 Python 3.10+，并检查网络。
pause
exit /b 1

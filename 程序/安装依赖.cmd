@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 听力随身练 - 安装运行环境
set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_CONFIG_FILE="
set "AUTO_MODE=0"
if /i "%~1"=="auto" set "AUTO_MODE=1"

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_LAUNCHER=py -3"
) else (
    set "PYTHON_LAUNCHER=python"
)
%PYTHON_LAUNCHER% --version >nul 2>nul
if errorlevel 1 goto no_python

rem 复制自其他电脑的 .venv 会指向原来的 Python 路径，这里检测并重建
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
    if errorlevel 1 (
        echo 检测到运行环境不可用（可能复制自其他电脑），正在重建...
        rmdir /s /q ".venv"
    )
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
echo 安装完成，不需要运行 python -m uiautomator2 init。
echo 首次连接手机时，程序会自动推送并启动核心 u2 服务。
if "%AUTO_MODE%"=="1" exit /b 0
echo 以后直接回到上一层文件夹，双击“开始答题.cmd”即可。
echo.
pause
exit /b 0

:no_python
echo.
echo 没有找到可用的 Python。请安装 64 位 Python 3.10 或更高版本，
echo 安装时勾选“Add Python to PATH”，装好后重新运行本文件。
if "%AUTO_MODE%"=="0" pause
exit /b 1

:error
echo.
echo 安装失败。请确认已安装 64 位 Python 3.10+，并检查网络。
if "%AUTO_MODE%"=="0" pause
exit /b 1

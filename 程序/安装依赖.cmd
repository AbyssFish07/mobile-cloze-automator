@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 听力随身练 - 安装运行环境
set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_CONFIG_FILE="
set "AUTO_MODE=0"
if /i "%~1"=="auto" set "AUTO_MODE=1"
set "PYTHON_EXE="

echo.
echo [1/3] 检测 Python 环境...
call :detect_python
if defined PYTHON_EXE goto python_ready

echo 没有找到可用的 Python 3.10+，将自动下载并安装。
call :install_python
if errorlevel 1 goto no_python
call :detect_python
if not defined PYTHON_EXE goto no_python

:python_ready
echo 使用 Python：%PYTHON_EXE%
"%PYTHON_EXE%" -c "import sys; print('Python ' + sys.version.split()[0])"

echo.
echo [2/3] 准备运行依赖...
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
    "%PYTHON_EXE%" -m venv .venv
    if errorlevel 1 goto error
)

echo 正在把 pip 用户默认源设置为清华镜像...
".venv\Scripts\python.exe" -m pip config --user set global.index-url "%PIP_INDEX_URL%"
if errorlevel 1 goto error

echo 正在通过清华镜像安装 uiautomator2 和 requests...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --index-url "%PIP_INDEX_URL%" -r requirements.txt
if errorlevel 1 goto error

echo.
echo [3/3] 准备 ADB...
if not exist ".tools\platform-tools\adb.exe" (
    echo 正在下载 Android Platform Tools...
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

:detect_python
rem 依次尝试 py 启动器、PATH 中的 python、常见安装目录，要求 3.10+
set "PYTHON_EXE="
where py >nul 2>nul
if not errorlevel 1 (
    for /f "delims=" %%I in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%I"
)
if defined PYTHON_EXE (
    "%PYTHON_EXE%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if errorlevel 1 set "PYTHON_EXE="
)
if defined PYTHON_EXE exit /b 0

rem 跳过 Microsoft Store 的 python.exe 占位程序，并逐个校验版本
for /f "delims=" %%I in ('where python 2^>nul') do (
    echo %%I | find /i "WindowsApps" >nul
    if errorlevel 1 if not defined PYTHON_EXE (
        "%%I" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if not errorlevel 1 set "PYTHON_EXE=%%I"
    )
)
if defined PYTHON_EXE exit /b 0

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%ProgramFiles%\Python310\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python313\python.exe"
) do (
    if exist "%%~P" if not defined PYTHON_EXE (
        "%%~P" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if not errorlevel 1 set "PYTHON_EXE=%%~P"
    )
)
exit /b 0

:install_python
set "PYTHON_VERSION=3.10.11"
set "PYTHON_INSTALLER=%TEMP%\python-%PYTHON_VERSION%-amd64.exe"
echo 正在下载 Python %PYTHON_VERSION%（约 28 MB）...
call :download_file "https://repo.huaweicloud.com/python/%PYTHON_VERSION%/python-%PYTHON_VERSION%-amd64.exe"
if errorlevel 1 (
    echo 华为云镜像不可用，改用阿里云镜像...
    call :download_file "https://mirrors.aliyun.com/python-release/windows/python-%PYTHON_VERSION%-amd64.exe"
)
if errorlevel 1 (
    echo 国内镜像都不可用，改用 Python 官方源...
    call :download_file "https://www.python.org/ftp/python/%PYTHON_VERSION%/python-%PYTHON_VERSION%-amd64.exe"
)
if errorlevel 1 exit /b 1

for %%A in ("%PYTHON_INSTALLER%") do set "INSTALLER_SIZE=%%~zA"
if not defined INSTALLER_SIZE exit /b 1
if %INSTALLER_SIZE% LSS 20000000 (
    echo 下载的安装包不完整，请检查网络后重试。
    del /f /q "%PYTHON_INSTALLER%" >nul 2>nul
    exit /b 1
)

echo 正在静默安装 Python（当前用户，不需要管理员权限）...
"%PYTHON_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_launcher=1 InstallLauncherAllUsers=0 Include_test=0 AssociateFiles=0
set "INSTALL_CODE=%ERRORLEVEL%"
if "%INSTALL_CODE%"=="0" goto install_python_done
if "%INSTALL_CODE%"=="3010" goto install_python_done
if "%INSTALL_CODE%"=="1638" goto install_python_done
echo Python 安装失败（代码 %INSTALL_CODE%）。
exit /b 1

:install_python_done
del /f /q "%PYTHON_INSTALLER%" >nul 2>nul
set "PATH=%LOCALAPPDATA%\Programs\Python\Python310;%LOCALAPPDATA%\Programs\Python\Python310\Scripts;%PATH%"
echo Python 安装完成。
exit /b 0

:download_file
echo 下载地址：%~1
if exist "%PYTHON_INSTALLER%" del /f /q "%PYTHON_INSTALLER%" >nul 2>nul
where curl >nul 2>nul
if not errorlevel 1 (
    curl -L --fail --connect-timeout 15 --retry 2 -o "%PYTHON_INSTALLER%" "%~1"
    if not errorlevel 1 if exist "%PYTHON_INSTALLER%" exit /b 0
)
echo 改用 PowerShell 下载，速度可能慢一些...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -UseBasicParsing -Uri '%~1' -OutFile '%PYTHON_INSTALLER%' -TimeoutSec 600; exit 0 } catch { exit 1 }"
if errorlevel 1 exit /b 1
if not exist "%PYTHON_INSTALLER%" exit /b 1
exit /b 0

:no_python
echo.
echo 没有找到可用的 Python，自动安装也没有成功。
echo 请检查网络后重新运行；也可以手动安装 64 位 Python 3.10 或更高版本，
echo 安装时勾选“Add Python to PATH”，装好后重新运行本文件。
if "%AUTO_MODE%"=="0" pause
exit /b 1

:error
echo.
echo 安装失败，请检查网络后重试。
if "%AUTO_MODE%"=="0" pause
exit /b 1

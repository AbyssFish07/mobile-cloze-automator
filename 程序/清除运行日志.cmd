@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 清除本地日志与进度

set "FAIL=0"

echo 本工具会处理以下三项，每一项都需要单独确认：
echo   1. 清空 程序\运行日志.txt
echo   2. 删除 程序\强化训练进度.json（删除后无法续跑）
echo   3. 清空 程序\debug 下的现场截图和 XML
echo.
echo 建议先停止答题并关闭进度看板。
echo.

set "DO_LOG="
set /p "DO_LOG=1/3 清空运行日志.txt？输入 Y 确认，直接回车跳过："
set "DO_PROGRESS="
set /p "DO_PROGRESS=2/3 删除强化训练进度.json？输入 Y 确认，直接回车跳过："
set "DO_DEBUG="
set /p "DO_DEBUG=3/3 清空 debug 现场文件？输入 Y 确认，直接回车跳过："

echo.
if /i "%DO_LOG%"=="Y" call :clear_log
if /i "%DO_PROGRESS%"=="Y" call :clear_progress
if /i "%DO_DEBUG%"=="Y" call :clear_debug

echo.
if "%FAIL%"=="1" (
    echo 处理结束，有项目未能删除；请按上方提示关闭占用程序后重试。
) else (
    echo 处理结束。
)
pause
exit /b %FAIL%

:clear_log
if not exist "运行日志.txt" (
    echo   - 运行日志.txt 不存在，跳过。
    exit /b 0
)
del /q "运行日志.txt" >nul 2>nul
if exist "运行日志.txt" (
    echo   - 运行日志.txt 删除失败，可能正被看板或答题程序占用。
    set "FAIL=1"
) else (
    echo   - 已清空 运行日志.txt。
)
exit /b 0

:clear_progress
if not exist "强化训练进度.json" (
    echo   - 强化训练进度.json 不存在，跳过。
    exit /b 0
)
del /q "强化训练进度.json" >nul 2>nul
if exist "强化训练进度.json" (
    echo   - 强化训练进度.json 删除失败，可能正被答题程序占用。
    set "FAIL=1"
) else (
    echo   - 已删除 强化训练进度.json，下次会从第 1 套重新开始。
)
exit /b 0

:clear_debug
if not exist "debug" (
    echo   - debug 目录不存在，跳过。
    exit /b 0
)
del /q "debug\*.*" >nul 2>nul
for /d %%D in ("debug\*") do rd /s /q "%%D" >nul 2>nul
set "LEFT=0"
for /f "delims=" %%F in ('dir /b /a "debug" 2^>nul') do set "LEFT=1"
if "%LEFT%"=="1" (
    echo   - debug 下仍有文件未能删除，可能正被占用。
    set "FAIL=1"
) else (
    echo   - 已清空 debug 现场文件。
)
exit /b 0

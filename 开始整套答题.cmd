@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 手机填空助手 - 连续完成多套
if not exist ".venv\Scripts\python.exe" (
    echo 请先双击“安装依赖.cmd”。
    pause
    exit /b 1
)

:run_set
echo 正在开启新的一套，请稍候...
echo.
".venv\Scripts\python.exe" phone_cloze_fast.py set --start %*
set "RUN_EXIT=%ERRORLEVEL%"
if not "%RUN_EXIT%"=="0" goto run_error

echo.
echo 本套流程已结束。按任意键开始新的一套，按 Q/q 退出 . . .
powershell -NoProfile -Command "$key = [Console]::ReadKey($true); if ($key.KeyChar -ceq 'q' -or $key.KeyChar -ceq 'Q') { exit 0 } else { exit 1 }"
if "%ERRORLEVEL%"=="0" goto quit
goto run_set

:run_error
echo.
echo 程序异常结束，退出码：%RUN_EXIT%。请查看上方错误信息。
pause
exit /b %RUN_EXIT%

:quit
echo 已退出。
exit /b 0

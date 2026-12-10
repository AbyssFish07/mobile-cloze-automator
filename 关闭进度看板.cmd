@echo off
chcp 65001 >nul
for /f "tokens=2 delims=," %%i in ('tasklist /fi "imagename eq pythonw.exe" /fo csv /nh 2^>nul') do taskkill /pid %%~i /f >nul 2>nul
echo 进度看板已关闭。
timeout /t 2 >nul

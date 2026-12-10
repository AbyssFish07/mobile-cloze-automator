@echo off
chcp 65001 >nul
title 手机选词填空 - GKD 快照测试
py "%~dp0phone_cloze_agent.py" snapshot "%~dp0samples\wechat_gkd_snapshot.zip"
echo.
pause

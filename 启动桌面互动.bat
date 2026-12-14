@echo off
chcp 65001 >nul
title AionsHome Desktop Companion
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\activate.bat" (
    call "%~dp0.venv\Scripts\activate.bat"
)

echo ========================================
echo   AionsHome 桌面互动启动中...
echo   启动后常驻系统托盘，右键可随时测试或暂停
echo ========================================

python -u desktop_companion.py
pause

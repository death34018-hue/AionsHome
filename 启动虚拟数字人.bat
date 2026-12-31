@echo off
title Start AionAvatar
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0AionAvatar\scripts\start-avatar.ps1" %*
if errorlevel 1 (
    echo.
    echo Failed to start AionAvatar.
    pause
    exit /b 1
)
exit /b 0

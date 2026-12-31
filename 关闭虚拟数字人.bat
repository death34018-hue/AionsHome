@echo off
title Stop AionAvatar
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0AionAvatar\scripts\stop-avatar.ps1" %*
if errorlevel 1 (
    pause
    exit /b 1
)
timeout /t 1 /nobreak >nul
exit /b 0

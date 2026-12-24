@echo off
setlocal
powershell.exe -NoProfile -File "%~dp0custom\setup-vision.ps1"
set "rc=%errorlevel%"
pause
exit /b %rc%

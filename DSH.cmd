@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "apply="
set "interactive=1"
if not "%~2"=="" goto :usage
if "%~1"=="" goto :run
set "interactive="
if /I "%~1"=="--check" goto :run
if /I not "%~1"=="--apply" goto :usage
set "apply=--apply"
:run
echo Windows MCP Personal ^| DSH Desktop ^| r11 preview
if not defined apply echo Preview only. Your DSH profile will NOT be changed.
call ".\Install.cmd" --dsh %apply%
set "rc=%errorlevel%"
if "%rc%"=="2" echo Restart DSH normally and check ControlStatus in a new chat.
if "%rc%"=="0" if not defined apply echo Check complete. To switch later, read DSH-START.md.
popd
if defined interactive pause
exit /b %rc%
:usage
echo Usage: DSH.cmd [--check ^| --apply]
popd
exit /b 1

@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "mode="
set "check="
set "pauseAfter=1"
set "dsh="
set "apply="
:options
if "%~1"=="" goto :ready
if /I "%~1"=="--standard" (
  set "mode=%mode% -StandardDesktop"
) else if /I "%~1"=="--observe" (
  set "mode=%mode% -Observe"
) else if /I "%~1"=="--admin" (
  set "mode=%mode% -AdminDesktop"
) else if /I "%~1"=="--dsh" (
  set "dsh=1"
  set "pauseAfter=0"
) else if /I "%~1"=="--apply" (
  set "apply=-Apply"
) else if /I "%~1"=="--check" (
  set "check=-Check"
) else if /I "%~1"=="--no-pause" (
  set "pauseAfter=0"
) else (
  echo Usage: Install.cmd [--standard ^| --observe ^| --admin] [--check] [--no-pause] [--dsh [--apply]]
  goto :fail
)
shift
goto :options
:ready
if defined dsh goto :dshSetup
if defined apply (
  echo --apply requires --dsh.
  popd
  exit /b 1
)
echo Windows MCP Personal - current permissions unless --admin is specified.
where.exe uv.exe >nul 2>&1 || (
  echo Install uv first: https://docs.astral.sh/uv/
  goto :fail
)
where.exe pwsh.exe >nul 2>&1 || (
  echo Install PowerShell 7 first: https://aka.ms/powershell
  goto :fail
)
set "target=client-config"
if exist "%target%" set "target=client-config-%RANDOM%-%RANDOM%"
pwsh.exe -NoProfile -NonInteractive -File ".\custom\setup.ps1" -ExportClients "%target%" %mode% %check%
if errorlevel 1 goto :fail
echo Config snippets are ready in "%CD%\%target%".
echo Merge only the entry you need. No client settings were changed.
popd
if "%pauseAfter%"=="1" pause
exit /b 0
:dshSetup
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -File ".\custom\dsh.ps1" %mode% %apply%
set "result=%errorlevel%"
if "%result%"=="1" echo DSH setup failed. Check script policy and folder permissions. See custom\README.md.
popd
exit /b %result%
:fail
echo Installation failed. See README.md.
popd
if "%pauseAfter%"=="1" pause
exit /b 1

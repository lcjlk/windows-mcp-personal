$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Install Windows-MCP Personal first." }
& $python -I -m windows_mcp.vision
exit $LASTEXITCODE

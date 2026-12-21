#Requires -Version 7.0
param(
    [string]$ExportClients = 'client-config',
    [switch]$SkipInstall,
    [switch]$Observe,
    [switch]$StandardDesktop,
    [switch]$AdminDesktop,
    [string]$GsudoPath,
    [switch]$Check
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if ($Check -and $AdminDesktop) { throw '自检只在当前权限运行。请去掉 -AdminDesktop 或 -Check。' }
if (Test-Path -LiteralPath $ExportClients) { throw '请选择一个不存在的导出目录。' }
if (-not $SkipInstall) {
    Push-Location -LiteralPath $root
    try {
        uv sync --locked --no-dev
        if ($LASTEXITCODE -ne 0) { throw 'uv sync 失败。' }
    } finally { Pop-Location }
}
$options = @{
    Observe=$Observe
    StandardDesktop=$StandardDesktop
    AdminDesktop=$AdminDesktop
    GsudoPath=$GsudoPath
}
$exporter = Join-Path $PSScriptRoot 'export-clients.ps1'
if ($Check) {
    $entry = & $exporter -AsEntry @options
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $entry | ConvertTo-Json -Depth 8 -Compress | & (Join-Path $root '.venv\Scripts\python.exe') -X utf8 (Join-Path $PSScriptRoot 'doctor.py')
    if ($LASTEXITCODE -ne 0) { throw 'MCP 自检失败，未导出配置。' }
}
& $exporter -OutputDir $ExportClients @options

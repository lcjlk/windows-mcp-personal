# Windows PowerShell 5.1 bootstrap. Install.cmd runs this in its own process.
param([switch]$Apply, [switch]$Observe, [switch]$StandardDesktop, [switch]$AdminDesktop)
$ErrorActionPreference = 'Stop'
if ($AdminDesktop -or ($Observe -and $StandardDesktop)) { throw 'Choose --observe or --standard for DSH.' }
$root = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $root
$profileRoot = Join-Path $HOME '.dsh\profiles\desktop'
if (!(Test-Path -LiteralPath "$profileRoot\cordis.patch.yml" -PathType Leaf)) {
    throw 'Start DeepSeek Harness Desktop once. Default desktop profile not found.'
}
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $digest = $sha.ComputeHash([IO.File]::ReadAllBytes("$profileRoot\cordis.patch.yml"))
    $profileHash = [BitConverter]::ToString($digest).Replace('-', '')
} finally { $sha.Dispose() }
$hosts = @(Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path } | Sort-Object Path -Unique)
if ($hosts.Count -ne 1) { throw 'Open one installation of DSH Desktop before setup.' }
$version = $hosts[0].ProductVersion
if ($version -notmatch '^0\.3\.\d+(\.\d+)?$') { throw "Unsupported DSH version: $version. Use regular export." }
Write-Host "[1/4] DSH $version | desktop | current user"
function Find-DesktopTool([string]$Name, [string[]]$Locations) {
    $cmd = Get-Command "$Name.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    foreach ($folder in $Locations) {
        if (!$folder) { continue }
        $file = Join-Path $folder "$Name.exe"
        if (Test-Path -LiteralPath $file -PathType Leaf) { return (Get-Item -LiteralPath $file).FullName }
    }
    throw "Missing $Name.exe. Install it or add its directory to PATH. See README."
}
$parent = Split-Path $root -Parent
$portable = $env:WINDOWS_MCP_TOOLS
if (!$portable) { $portable = Join-Path $root 'windows-mcp-tools' }
$pwsh = Find-DesktopTool pwsh @("$env:ProgramFiles\PowerShell\7", "$env:LOCALAPPDATA\Microsoft\WinGet\Links", "$portable\pwsh")
$uv = Find-DesktopTool uv @("$HOME\.local\bin", "$env:LOCALAPPDATA\Microsoft\WinGet\Links", "$portable\uv")
Write-Host "[2/4] Locked dependencies | uv: $uv | PowerShell: $pwsh"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $root '.venv'
$localCache = Join-Path $root '.uv-cache-dsh'
$env:UV_LINK_MODE = 'copy'
$env:UV_NO_PROGRESS = '1'
$pin = (Get-Content -LiteralPath '.python-version' -Raw).Trim()
if ($env:WINDOWS_MCP_TOOLS -and !$env:UV_PYTHON_INSTALL_DIR -and (Test-Path -LiteralPath "$parent\uv-python\cpython-$pin-windows-x86_64-none\python.exe")) {
    $env:UV_PYTHON_INSTALL_DIR = "$parent\uv-python"
}
$syncArgs = @('sync', '--locked', '--no-dev', '--inexact', '--quiet')
$inUse = Get-Process -Name 'windows-mcp' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq "$root\.venv\Scripts\windows-mcp.exe" }
$ready = $false
if ($inUse) {
    & $uv @syncArgs --offline --check --cache-dir $localCache
    if ($LASTEXITCODE) { throw 'This installation is running. Extract the new version to a separate directory.' }
    $ready = $true
}
if (!$ready -and !(Test-Path -LiteralPath $localCache)) {
    # No network or downloads on the shared-cache path. Skip a locked cache.
    $cache = & $uv cache dir
    if ($cache -and (Test-Path -LiteralPath "$cache\.lock")) {
        $probe = $null
        try {
            $probe = [IO.File]::Open("$cache\.lock", 'Open', 'Read', 'ReadWrite')
            $null = $probe.ReadByte()
            $available = $true
        } catch { $available = $false }
        finally { if ($probe) { $probe.Dispose() } }
        if ($available) {
            Write-Host 'Trying existing uv cache offline.'
            $previous = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                & $uv @syncArgs --offline 2>$null
                $ready = ($LASTEXITCODE -eq 0)
            } finally { $ErrorActionPreference = $previous }
        }
    }
}
if (!$ready) {
    Write-Host 'Using installation-specific uv cache. Missing dependencies may need downloading.'
    & $uv @syncArgs --cache-dir $localCache
    if ($LASTEXITCODE) { throw 'uv sync failed. Check uv write access to the installation folder, network access and concurrent installers.' }
}
$export = Join-Path $root ('client-config-dsh-' + [guid]::NewGuid().ToString('N').Substring(0,8))
$options = @()
if ($Observe) { $options += '-Observe' }
& $pwsh -NoProfile -NonInteractive -File "$PSScriptRoot\export-clients.ps1" -OutputDir $export @options
if ($LASTEXITCODE) { throw 'Export failed.' }
Write-Host '[3/4] Checking the DSH stdio profile and tool list'
$options = @()
if ($Observe) { $options += '--observe' }
if ($Apply) { $options += '--apply' }
& "$root\.venv\Scripts\python.exe" -X utf8 "$PSScriptRoot\dsh_profile.py" $profileRoot $export $version $profileHash @options
exit $LASTEXITCODE

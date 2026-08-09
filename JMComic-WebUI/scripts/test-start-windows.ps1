$ErrorActionPreference = 'Stop'

$webUiDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$projectDir = (Resolve-Path (Join-Path $webUiDir '..')).Path
$launcher = Join-Path $webUiDir 'start-windows.ps1'
$doubleClickLaunchers = @(Get-ChildItem -LiteralPath $projectDir -Filter '*WebUI-Windows.cmd' -File)
$port = if ($env:JM_WEBUI_PORT) { [int]$env:JM_WEBUI_PORT } else { 8765 }

if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "Missing Windows PowerShell launcher: $launcher"
}

if ($doubleClickLaunchers.Count -ne 1) {
    throw "Expected one Windows double-click launcher, found $($doubleClickLaunchers.Count)."
}

$output = & $launcher -Check 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) {
    throw "Windows launcher check failed: $output"
}

if ($output -notmatch 'WINDOWS_LAUNCHER_CHECK=PASS') {
    throw "Windows launcher did not return the pass marker: $output"
}

if ($output -notmatch '\.venv\\Scripts\\python\.exe') {
    throw "Windows launcher does not use the virtual environment interpreter: $output"
}

$listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $existingOutput = & $launcher -NoBrowser 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0 -or $existingOutput -notmatch 'already running') {
        throw "Windows launcher did not recognize the existing WebUI service: $existingOutput"
    }
}

Write-Output 'WINDOWS_LAUNCHER_TEST=PASS'

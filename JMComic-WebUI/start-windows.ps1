param(
    [switch]$Check,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$projectDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $projectDir 'JMComic-Crawler-Python\.venv\Scripts\python.exe'
$port = if ($env:JM_WEBUI_PORT) { [int]$env:JM_WEBUI_PORT } else { 8765 }
if ($port -lt 1 -or $port -gt 65535) {
    Write-Error "JM_WEBUI_PORT must be between 1 and 65535: $port"
    exit 2
}
$url = "http://127.0.0.1:$port/"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Error "JM Python environment was not found: $python"
    Write-Error 'Run the Windows installation steps in README.md first.'
    exit 2
}

if ($Check) {
    Write-Output "PYTHON=$python"
    Write-Output "URL=$url"
    Write-Output 'WINDOWS_LAUNCHER_CHECK=PASS'
    exit 0
}

$listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3
        if ($response.StatusCode -eq 200 -and $response.Content -match '<title>JM Library') {
            Write-Output "JMComic WebUI is already running: $url"
            if (-not $NoBrowser) {
                Start-Process $url
            }
            exit 0
        }
    }
    catch {
        # A different process can occupy the port. Report it below.
    }
    Write-Error "Port $port is already occupied by process $($listener.OwningProcess)."
    exit 3
}

$env:JM_WEBUI_PYTHON = $python
$env:PYTHONUNBUFFERED = '1'
$browserJob = $null

if (-not $NoBrowser) {
    $browserJob = Start-Job -ScriptBlock {
        param($targetUrl)
        Start-Sleep -Seconds 1
        Start-Process $targetUrl
    } -ArgumentList $url
}

Write-Output "Starting JMComic WebUI: $url"
Write-Output 'Keep this window open. Press Ctrl+C to stop the service.'

Push-Location $PSScriptRoot
try {
    & $python -m backend.app
    exit $LASTEXITCODE
}
finally {
    Pop-Location
    if ($browserJob) {
        Stop-Job $browserJob -ErrorAction SilentlyContinue
        Remove-Job $browserJob -Force -ErrorAction SilentlyContinue
    }
}

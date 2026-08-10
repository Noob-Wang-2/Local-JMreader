param([int]$Port = 18766)

$ErrorActionPreference = 'Stop'
$webUiDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$projectDir = (Resolve-Path (Join-Path $webUiDir '..')).Path
$python = Join-Path $projectDir 'JMComic-Crawler-Python\.venv\Scripts\python.exe'
$runtimeRoot = Join-Path (Split-Path $projectDir -Parent) 'runtime-smoke'
New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null

$env:JM_WEBUI_PORT = [string]$Port
$env:JM_WEBUI_DATA_DIR = Join-Path $runtimeRoot 'data'
$env:JM_WEBUI_DOWNLOADS_DIR = Join-Path $runtimeRoot 'downloads'
$env:JM_WEBUI_EXPORTS_DIR = Join-Path $runtimeRoot 'exports'
$env:PYTHONUNBUFFERED = '1'
$stdout = Join-Path $runtimeRoot 'stdout.log'
$stderr = Join-Path $runtimeRoot 'stderr.log'
$process = Start-Process -FilePath $python -ArgumentList '-m', 'backend.app' -WorkingDirectory $webUiDir -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru

try {
    $response = $null
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        try {
            $response = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 1
            if ($response.StatusCode -eq 200) { break }
        }
        catch {
            Start-Sleep -Milliseconds 200
        }
    }
    if (-not $response -or $response.StatusCode -ne 200 -or $response.Content -notmatch '<title>JM Library') {
        throw "WebUI smoke test failed. Logs: $stdout and $stderr"
    }
    $auth = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/auth/status" -TimeoutSec 3
    $scan = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/scan/status" -TimeoutSec 3
    if (-not $auth.authenticated) { throw 'Loopback authentication was not accepted.' }
    Write-Output "HTTP_STATUS=$($response.StatusCode)"
    Write-Output "SCAN_STATUS=$(if ($scan.task) { $scan.task.status } else { 'idle' })"
    Write-Output 'WINDOWS_SMOKE_TEST=PASS'
}
finally {
    if (-not $process.HasExited) {
        Stop-Process -Id $process.Id
    }
    Wait-Process -Id $process.Id -ErrorAction SilentlyContinue
}

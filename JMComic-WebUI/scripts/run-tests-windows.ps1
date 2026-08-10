$ErrorActionPreference = 'Stop'

$webUiDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$projectDir = (Resolve-Path (Join-Path $webUiDir '..')).Path
$python = Join-Path $projectDir 'JMComic-Crawler-Python\.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "JM Python environment was not found: $python"
}

Push-Location $webUiDir
try {
    & $python -m unittest discover -s backend/tests -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $python -m unittest discover -s continuous_comic/tests -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
        throw 'Node.js is required for the frontend test suite.'
    }
    & node --test frontend/tests/*.test.mjs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Get-ChildItem frontend/src -Filter '*.js' | ForEach-Object {
        & node --check $_.FullName
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    & node --check frontend/src/polling.mjs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    & $PSScriptRoot/test-start-windows.ps1
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Output 'WINDOWS_TEST_SUITE=PASS'
}
finally {
    Pop-Location
}

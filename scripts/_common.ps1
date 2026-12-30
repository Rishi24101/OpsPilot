Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:TEMP = Join-Path $ProjectRoot 'tmp'
$env:TMP = $env:TEMP
$env:npm_config_cache = Join-Path $env:TEMP 'npm-cache'
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null

function Resolve-OpsPilotPython {
    $candidates = @(
        (Join-Path $ProjectRoot '.venv\Scripts\python.exe'),
        (Join-Path $ProjectRoot 'backend\.venv\Scripts\python.exe')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            & $candidate -c 'import fastapi, langgraph, qdrant_client, uvicorn' 2>$null
            if ($LASTEXITCODE -eq 0) { return $candidate }
        }
    }
    throw "No complete Python environment found on D:. See README no-Docker setup."
}

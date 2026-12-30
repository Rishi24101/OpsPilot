param([ValidateSet('backend-demo','api','demo')][string]$DataMode = 'backend-demo')
. (Join-Path $PSScriptRoot '_common.ps1')
$env:VITE_DATA_MODE = $DataMode
$env:VITE_API_BASE = '/api/v1'
$frontend = Join-Path $ProjectRoot 'frontend'
if (-not (Test-Path -LiteralPath (Join-Path $frontend 'node_modules'))) {
    throw 'Frontend dependencies are missing. Run npm.cmd ci --cache D:\OpsPilot\tmp\npm-cache from frontend.'
}
Push-Location $frontend
try {
    Write-Host "OpsPilot $DataMode UI: http://127.0.0.1:5173"
    & npm.cmd run dev -- --host 127.0.0.1
} finally { Pop-Location }

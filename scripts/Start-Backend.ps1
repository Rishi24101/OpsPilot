param([ValidateSet('demo','development')][string]$Mode = 'demo')
. (Join-Path $PSScriptRoot '_common.ps1')
$python = Resolve-OpsPilotPython
$env:APP_ENV = $Mode
$env:OPSPILOT_DEBUG = 'false'
Push-Location (Join-Path $ProjectRoot 'backend')
try {
    Write-Host "OpsPilot $Mode API: http://127.0.0.1:8000/api/v1/docs"
    & $python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
} finally { Pop-Location }

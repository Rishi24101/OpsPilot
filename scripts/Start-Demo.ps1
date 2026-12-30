. (Join-Path $PSScriptRoot '_common.ps1')
$python = Resolve-OpsPilotPython
$env:APP_ENV = 'demo'
$env:OPSPILOT_DEBUG = 'false'
$stdout = Join-Path $env:TEMP 'opspilot-demo-backend.log'
$stderr = Join-Path $env:TEMP 'opspilot-demo-backend-error.log'
$backend = Start-Process -FilePath $python -ArgumentList @('-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000','--no-access-log') -WorkingDirectory (Join-Path $ProjectRoot 'backend') -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
try {
    $ready = $false
    for ($attempt = 0; $attempt -lt 90; $attempt++) {
        if ($backend.HasExited) { throw "Demo backend exited. Check $stderr" }
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health/ready' -TimeoutSec 2
            if ($health.ready -eq $true -and $health.environment -eq 'demo') { $ready = $true; break }
        } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $ready) { throw "Demo backend did not become ready. Check $stderr" }
    Write-Host 'Backend ready. Starting frontend; press Ctrl+C to stop both processes.'
    & (Join-Path $PSScriptRoot 'Start-Frontend.ps1') -DataMode backend-demo
} finally {
    if (-not $backend.HasExited) { Stop-Process -Id $backend.Id -Force }
}

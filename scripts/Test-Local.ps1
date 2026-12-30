. (Join-Path $PSScriptRoot '_common.ps1')
$python = Resolve-OpsPilotPython
Push-Location (Join-Path $ProjectRoot 'backend')
try {
    & $python -m pytest -q -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw 'Backend tests failed.' }
} finally { Pop-Location }
Push-Location (Join-Path $ProjectRoot 'frontend')
try {
    foreach ($task in @('typecheck','lint','test','build')) {
        & npm.cmd run $task
        if ($LASTEXITCODE -ne 0) { throw "Frontend $task failed." }
    }
} finally { Pop-Location }

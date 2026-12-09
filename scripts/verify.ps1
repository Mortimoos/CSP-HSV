$ErrorActionPreference = "Stop"

$RepositoryRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepositoryRoot
try {
    Write-Host "Compiling Python sources..." -ForegroundColor Cyan
    python -m py_compile `
        ".\OKLCH-HSV.py" `
        ".\csp_direct.py" `
        ".\csp_direct_profiles.py"
    if ($LASTEXITCODE -ne 0) {
        throw "Python compilation failed."
    }

    Write-Host "Running automated tests..." -ForegroundColor Cyan
    python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) {
        throw "Automated tests failed."
    }

    Write-Host "Verification passed." -ForegroundColor Green
} finally {
    Pop-Location
}

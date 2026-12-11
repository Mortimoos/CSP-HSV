param([string]$Python = "python")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed" }
    $BuildPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    & $BuildPython -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    & .\native\build_native.ps1 -WithTestTarget
    & $BuildPython -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
    & $BuildPython tests/native_bridge_smoke.py
    if ($LASTEXITCODE -ne 0) { throw "Native smoke test failed" }
    & $BuildPython scripts/collect_licenses.py
    if ($LASTEXITCODE -ne 0) { throw "License collection failed" }
    & $BuildPython -m PyInstaller --noconfirm --clean CSP-Color-Picker.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    & $BuildPython scripts/package_release.py
    if ($LASTEXITCODE -ne 0) { throw "Release packaging failed" }
    Write-Host "Release package: dist\CSP-Color-Picker-8.7.1-Windows-x64.zip"
} finally { Pop-Location }

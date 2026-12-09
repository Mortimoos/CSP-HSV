param(
    [switch]$WithTestTarget
)

$ErrorActionPreference = "Stop"

$NativeRoot = $PSScriptRoot
$OutputDir = Join-Path $NativeRoot "bin"
$BuildDir = Join-Path $NativeRoot "build"
$Source = Join-Path $NativeRoot "csp_direct_bridge.cpp"
$Output = Join-Path $OutputDir "csp_direct_bridge.dll"
$VsWhere = (Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe")

if (-not (Test-Path -LiteralPath $Source)) {
    throw "Missing native bridge source: $Source"
}
if (-not (Test-Path -LiteralPath $VsWhere)) {
    throw "Visual Studio Build Tools were not found (vswhere.exe is missing)."
}

$InstallPath = & $VsWhere -latest -products * `
    -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 `
    -property installationPath
if (-not $InstallPath) {
    throw "Install the Visual Studio C++ x64 Build Tools before building the bridge."
}

$VcVars = Join-Path $InstallPath "VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path -LiteralPath $VcVars)) {
    throw "Could not find vcvars64.bat under $InstallPath"
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

$Object = Join-Path $BuildDir "csp_direct_bridge.obj"
$ImportLibrary = Join-Path $BuildDir "csp_direct_bridge.lib"
$ProgramDatabase = Join-Path $BuildDir "csp_direct_bridge.pdb"
$Compile = '"{0}" && cl /nologo /std:c++17 /O2 /GL /LD /EHsc /W4 /DUNICODE /D_UNICODE /Fo"{1}" "{2}" /link /LTCG /OUT:"{3}" /IMPLIB:"{4}" /PDB:"{5}" user32.lib kernel32.lib' -f $VcVars, $Object, $Source, $Output, $ImportLibrary, $ProgramDatabase
& $env:ComSpec /d /s /c $Compile
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Output)) {
    throw "Native bridge build failed."
}

Write-Host "Built: $Output" -ForegroundColor Green

if ($WithTestTarget) {
    $TestSource = Join-Path $NativeRoot "direct_bridge_test_target.cpp"
    $TestOutput = Join-Path $OutputDir "direct_bridge_test_target.exe"
    $TestObject = Join-Path $BuildDir "direct_bridge_test_target.obj"
    $TestPdb = Join-Path $BuildDir "direct_bridge_test_target.pdb"
    $TestCompile = '"{0}" && cl /nologo /std:c++17 /O2 /EHsc /W4 /DUNICODE /D_UNICODE /Fo"{1}" "{2}" /link /OUT:"{3}" /PDB:"{4}" user32.lib kernel32.lib' -f $VcVars, $TestObject, $TestSource, $TestOutput, $TestPdb
    & $env:ComSpec /d /s /c $TestCompile
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $TestOutput)) {
        throw "Native bridge test-target build failed."
    }
    Write-Host "Built test target: $TestOutput" -ForegroundColor Green
}

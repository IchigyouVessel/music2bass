param(
    [switch]$RealModels,
    [switch]$Browser,
    [switch]$All
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv。请先运行 .\scripts\setup.ps1。" }
$env:PYTHONUTF8 = "1"

if ($All) {
    & $Python -m pytest -q
    exit $LASTEXITCODE
}
if ($RealModels) {
    & $Python -m pytest -q -m slow -s
    exit $LASTEXITCODE
}
if ($Browser) {
    & $Python -m pytest -q -m e2e -s
    exit $LASTEXITCODE
}
& $Python -m pytest -q -m "not slow and not e2e"
exit $LASTEXITCODE


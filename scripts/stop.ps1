$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $Root "data"
foreach ($name in @("api", "worker")) {
    $pidFile = Join-Path $DataDir "$name.pid"
    if (Test-Path $pidFile) {
        $processId = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($processId) {
            $proc = Get-Process -Id ([int]$processId) -ErrorAction SilentlyContinue
            if ($proc) {
                Stop-Process -Id ([int]$processId) -Force -ErrorAction SilentlyContinue
                Write-Host "已停止 $name 进程（PID $processId）。"
            }
        }
        Remove-Item $pidFile -ErrorAction SilentlyContinue
    }
}


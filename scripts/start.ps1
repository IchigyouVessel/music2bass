param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1",
    [switch]$Foreground
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv。请先运行 .\scripts\setup.ps1。" }
if (-not (Test-Path "node_modules\@coderline\alphatab\package.json")) { throw "未安装 Node 导出依赖。请先运行 .\scripts\setup.ps1。" }

$DataDir = Join-Path $Root "data"
New-Item -ItemType Directory -Force -Path $DataDir, (Join-Path $DataDir "logs") | Out-Null
$env:M2B_DATA_DIR = $DataDir
$env:PYTHONUTF8 = "1"

$ApiPidFile = Join-Path $DataDir "api.pid"
$WorkerPidFile = Join-Path $DataDir "worker.pid"

function Test-PidFileAlive([string]$PidFile) {
    if (-not (Test-Path $PidFile)) { return $false }
    $oldPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $oldPid) { return $false }
    return [bool](Get-Process -Id ([int]$oldPid) -ErrorAction SilentlyContinue)
}

if (Test-PidFileAlive $ApiPidFile) {
    $old = (Get-Content $ApiPidFile | Select-Object -First 1)
    Write-Host "Music2Bass API 已在运行（PID $old）。如需重启请先运行 .\scripts\stop.ps1。" -ForegroundColor Yellow
    Write-Host "URL: http://${BindHost}:${Port}/"
    exit 0
}

if ($Foreground) {
    Write-Host "前台模式：启动 worker（后台）与 API（当前终端）..." -ForegroundColor Cyan
    $worker = Start-Process -FilePath $Python -ArgumentList @("-m", "music2bass.worker") -WorkingDirectory $Root -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $DataDir "logs\worker.stdout.log") -RedirectStandardError (Join-Path $DataDir "logs\worker.stderr.log")
    Set-Content -Path $WorkerPidFile -Value $worker.Id -Encoding ascii
    try {
        & $Python -m uvicorn music2bass.api:app --host $BindHost --port $Port
    } finally {
        if (Test-PidFileAlive $WorkerPidFile) { Stop-Process -Id ([int](Get-Content $WorkerPidFile | Select-Object -First 1)) -Force -ErrorAction SilentlyContinue }
        Remove-Item $WorkerPidFile -ErrorAction SilentlyContinue
    }
    exit $LASTEXITCODE
}

Write-Host "启动独立 worker（SQLite 持久队列，单 worker）..." -ForegroundColor Cyan
$worker = Start-Process -FilePath $Python -ArgumentList @("-m", "music2bass.worker") -WorkingDirectory $Root -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $DataDir "logs\worker.stdout.log") -RedirectStandardError (Join-Path $DataDir "logs\worker.stderr.log")
Set-Content -Path $WorkerPidFile -Value $worker.Id -Encoding ascii

Write-Host "启动 FastAPI (uvicorn) 并托管原生 HTML 前端..." -ForegroundColor Cyan
$api = Start-Process -FilePath $Python -ArgumentList @("-m", "uvicorn", "music2bass.api:app", "--host", $BindHost, "--port", "$Port") -WorkingDirectory $Root -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $DataDir "logs\api.stdout.log") -RedirectStandardError (Join-Path $DataDir "logs\api.stderr.log")
Set-Content -Path $ApiPidFile -Value $api.Id -Encoding ascii

$url = "http://${BindHost}:${Port}/"
$ready = $false
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $health = Invoke-RestMethod -Uri "${url}health" -TimeoutSec 3
        if ($health.api -eq "ok") { $ready = $true; break }
    } catch { }
}

if (-not $ready) {
    Write-Host "API 未能在 20 秒内就绪。请检查 $DataDir\logs\api.stderr.log" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "Music2Bass 已启动" -ForegroundColor Green
Write-Host "  Web UI : $url"
Write-Host "  Health : ${url}health  (status=$($health.status))"
Write-Host "  API    : $($api.Id)   Worker: $($worker.Id)"
Write-Host "  Logs   : $DataDir\logs\"
Write-Host "停止：.\scripts\stop.ps1"


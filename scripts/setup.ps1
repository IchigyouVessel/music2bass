param(
    [switch]$SkipNode,
    [switch]$SkipModels,
    [switch]$Offline,
    [switch]$InstallBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Assert-Command([string]$Name, [string]$Hint) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "$Name 未找到。$Hint"
    }
}

Write-Host "== Music2Bass setup ==" -ForegroundColor Cyan
Write-Host "Repository: $Root"

Assert-Command "uv" "请先安装 uv（Python 包管理器），例如：winget install astral-sh.uv"
Assert-Command "node" "请先安装 Node.js 20 或更高版本。"
Assert-Command "npm" "请安装随 Node.js 提供的 npm。"

$nodeVersion = (& node --version).Trim()
$nodeMajor = [int](($nodeVersion -replace "^v", "") -split "\.")[0]
if ($nodeMajor -lt 20) { throw "需要 Node.js 20+，当前为 $nodeVersion。" }
Write-Host "[ok] Node $nodeVersion / npm $(& npm --version)"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[1/5] 创建 Python 3.11 虚拟环境 .venv ..." -ForegroundColor Cyan
    & uv venv --python 3.11 .venv
    if ($LASTEXITCODE -ne 0) { throw "uv venv 失败（退出码 $LASTEXITCODE）。" }
} else {
    Write-Host "[1/5] 复用现有 .venv 并同步锁定依赖 ..." -ForegroundColor Cyan
}

Write-Host "[2/5] 安装锁定的 Python 依赖（requirements.lock）..." -ForegroundColor Cyan
& uv pip sync requirements.lock --python ".venv\Scripts\python.exe"
if ($LASTEXITCODE -ne 0) { throw "uv pip sync 失败（退出码 $LASTEXITCODE）。" }
& uv pip install --python ".venv\Scripts\python.exe" --no-deps -r requirements-basic-pitch.lock
if ($LASTEXITCODE -ne 0) { throw "安装 basic-pitch 失败（退出码 $LASTEXITCODE）。" }
& uv pip install --python ".venv\Scripts\python.exe" --no-deps -e .
if ($LASTEXITCODE -ne 0) { throw "安装 music2bass 包失败（退出码 $LASTEXITCODE）。" }

if (-not $SkipNode) {
    Write-Host "[3/5] 安装锁定的 Node 导出依赖（npm ci）..." -ForegroundColor Cyan
    & npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "npm ci 失败（退出码 $LASTEXITCODE）。" }
} else {
    Write-Host "[3/5] 跳过 Node 依赖（-SkipNode）"
}

if (-not (Test-Path "node_modules\@coderline\alphatab\dist\alphaTab.min.js")) {
    throw "node_modules 中缺少 @coderline/alphatab 1.9.0；请不要使用 -SkipNode 运行首次安装。"
}
Write-Host "[4/5] 将 alphaTab 浏览器运行包复制为本地静态资源 frontend/vendor/alphatab ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path "frontend\vendor\alphatab\font","frontend\vendor\alphatab\soundfont" | Out-Null
Copy-Item "node_modules\@coderline\alphatab\dist\alphaTab.min.js" "frontend\vendor\alphatab\alphaTab.min.js" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\alphaTab.worker.min.mjs" "frontend\vendor\alphatab\alphaTab.worker.min.mjs" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\font\Bravura.woff2" "frontend\vendor\alphatab\font\Bravura.woff2" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\font\Bravura.woff" "frontend\vendor\alphatab\font\Bravura.woff" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\font\Bravura-OFL.txt" "frontend\vendor\alphatab\font\Bravura-OFL.txt" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\soundfont\sonivox.sf2" "frontend\vendor\alphatab\soundfont\sonivox.sf2" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\soundfont\LICENSE" "frontend\vendor\alphatab\soundfont\LICENSE" -Force
Copy-Item "node_modules\@coderline\alphatab\dist\soundfont\README.md" "frontend\vendor\alphatab\soundfont\README.md" -Force
if (Test-Path "node_modules\@coderline\alphatab\LICENSE") {
    Copy-Item "node_modules\@coderline\alphatab\LICENSE" "frontend\vendor\alphatab\LICENSE-alphaTab.txt" -Force
}

if (-not $SkipModels) {
    Write-Host "[5/5] 下载/校验模型权重到本地 models/（不进入 git，可离线复用）..." -ForegroundColor Cyan
    $modelArgs = @("scripts\download_models.py")
    if ($Offline) { $modelArgs += "--offline" }
    & ".venv\Scripts\python.exe" @modelArgs
    if ($LASTEXITCODE -ne 0) { throw "模型权重下载失败（退出码 $LASTEXITCODE）。已有缓存时可使用 -Offline。" }
} else {
    Write-Host "[5/5] 跳过模型权重下载（-SkipModels）；运行时缺失会在 /health 与任务错误中明确报告。"
}

if ($InstallBrowser) {
    Write-Host "[browser] 安装 Playwright Chromium 供浏览器 E2E 使用 ..." -ForegroundColor Cyan
    & ".venv\Scripts\python.exe" -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Playwright Chromium 安装失败。" }
}

Write-Host ""
Write-Host "安装完成。下一步：" -ForegroundColor Green
Write-Host "  .\scripts\start.ps1            # 启动 API + 独立 worker，打开 http://127.0.0.1:8000/"
Write-Host "  .\scripts\test.ps1             # 运行快速单元/API 测试"
Write-Host "  .\scripts\test.ps1 -RealModels # 运行真实 Demucs + Basic Pitch 三模式 E2E"
Write-Host "  .\scripts\test.ps1 -Browser    # 运行 Playwright 浏览器 E2E（需 Chrome 或 -InstallBrowser）"

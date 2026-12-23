@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
title Music2Bass

set "PORT=8000"
if defined M2B_PORT set "PORT=%M2B_PORT%"
set "BASE_URL=http://127.0.0.1:%PORT%/"
set "HEALTH_URL=%BASE_URL%health"
set "OPEN_BROWSER=1"

if /i "%~1"=="stop" goto :do_stop
if /i "%~1"=="--no-browser" set "OPEN_BROWSER=0"
if /i "%~1"=="-n" set "OPEN_BROWSER=0"

echo ============================================================
echo   Music2Bass - 一键启动
 echo   音轨分离 / Bass Version 改写 / 主旋律改成贝斯 / 四线谱演奏
echo ============================================================
echo.

rem 服务已在运行时，直接打开页面，避免重复启动。
powershell -NoProfile -Command "try { $h = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($h.api -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    echo [信息] Music2Bass 服务已在运行：
    echo        %BASE_URL%
    if "!OPEN_BROWSER!"=="1" start "" "%BASE_URL%"
    echo.
    echo 停止服务请在命令行运行：music2bass.bat stop
    ping -n 4 127.0.0.1 >nul
    exit /b 0
)

rem 检查最小前置条件。
where uv >nul 2>&1
if errorlevel 1 (
    echo [错误] 未找到 uv。请先安装 uv 后重试。
    echo        安装参考：winget install astral-sh.uv
    goto :fail
)
where node >nul 2>&1
if errorlevel 1 (
    echo [错误] 未找到 Node.js。请安装 Node.js 20 或更高版本后重试。
    echo        下载地址：https://nodejs.org/
    goto :fail
)
where npm >nul 2>&1
if errorlevel 1 (
    echo [错误] 未找到 npm。请重新安装包含 npm 的 Node.js 20+ 后重试。
    goto :fail
)

rem 判断是否首次运行或环境不完整，只在需要时运行 setup.ps1。
set "NEED_SETUP=0"
if not exist ".venv\Scripts\python.exe" set "NEED_SETUP=1"
if not exist "node_modules\@coderline\alphatab\package.json" set "NEED_SETUP=1"
if not exist "frontend\vendor\alphatab\alphaTab.min.js" set "NEED_SETUP=1"
if not exist "frontend\vendor\alphatab\font\Bravura.woff2" set "NEED_SETUP=1"
if not exist "frontend\vendor\alphatab\soundfont\sonivox.sf2" set "NEED_SETUP=1"
if "!NEED_SETUP!"=="0" (
    ".venv\Scripts\python.exe" -c "from music2bass.config import Settings, find_demucs_weight; s=Settings.from_env(); raise SystemExit(0 if (s.basic_pitch_model_path.is_file() and find_demucs_weight(s.demucs_cache_dir) is not None) else 1)" >nul 2>&1
    if errorlevel 1 set "NEED_SETUP=1"
)

if "!NEED_SETUP!"=="1" (
    echo [1/2] 首次运行或环境不完整：安装锁定依赖、FFmpeg 并下载模型权重。
    echo       首次需要联网，模型约 55 MB；之后的启动会跳过这一步。
    echo.
    powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\setup.ps1"
    if errorlevel 1 (
        echo.
        echo [错误] 安装失败，请查看上方错误信息。
        goto :fail
    )
    echo.
) else (
    echo [1/2] 本地环境与模型缓存已就绪，跳过安装。
)

echo [2/2] 正在启动 API 与独立 worker...
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start.ps1" -Port %PORT%
if errorlevel 1 (
    echo.
    echo [错误] 服务启动失败，请检查 data\logs\ 下的日志。
    goto :fail
)

powershell -NoProfile -Command "try { $h = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 5; if ($h.status -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo.
    echo [错误] API 已启动，但关键依赖未完全就绪。
    echo        请查看 %HEALTH_URL% 的 dependencies，或运行 scripts\setup.ps1 修复。
    goto :fail
)

if "!OPEN_BROWSER!"=="1" (
    start "" "%BASE_URL%"
    echo [完成] 已启动并打开浏览器：%BASE_URL%
) else (
    echo [完成] 已启动：%BASE_URL%
)
echo.
echo 停止服务请在命令行运行：music2bass.bat stop
echo 日志目录：data\logs\
echo 本窗口 5 秒后自动关闭...
ping -n 6 127.0.0.1 >nul
exit /b 0

:do_stop
echo 正在停止 Music2Bass 服务...
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\stop.ps1"
if errorlevel 1 goto :fail
echo 已停止。
ping -n 3 127.0.0.1 >nul
exit /b 0

:fail
echo.
echo ============================================================
echo  启动未完成，请查看上方错误或 data\logs\ 下的日志。
echo  手动排查命令：
echo    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
echo    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start.ps1
echo ============================================================
pause
exit /b 1

@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo  SCOUTING_SERVE  -  临时公网隧道（Cloudflare Quick Tunnel）
echo ============================================================
echo.

set "LOG=%~dp0tunnel.log"
set "URLFILE=%~dp0tunnel-url.txt"

rem ---- 找 cloudflared：便携 exe 优先，其次 PATH（MSI 安装），最后两个默认安装目录 ----
set "CF="
if exist "%~dp0cloudflared\cloudflared.exe" set "CF=%~dp0cloudflared\cloudflared.exe"
if not defined CF for /f "delims=" %%i in ('where cloudflared 2^>nul') do if not defined CF set "CF=%%i"
if not defined CF for %%p in ("C:\Program Files\cloudflared\cloudflared.exe" "C:\Program Files (x86)\cloudflared\cloudflared.exe") do if not defined CF if exist "%%~p" set "CF=%%~p"

if not defined CF (
  echo [错误] 没找到 cloudflared（三种位置都没有）
  echo.
  echo 任选一种装好再双击本文件：
  echo   1. 免安装 exe，放到：
  echo        %~dp0cloudflared\cloudflared.exe
  echo   2. MSI 安装包（装完在 PATH 里就能被找到）
  echo.
  echo 下载地址和国内镜像做法见：
  echo     deploy\公网接入配置指南.md  第 1.1 节
  echo.
  pause
  exit /b 1
)
echo 使用 cloudflared： %CF%

echo [1/3] 检查本地后端是否在跑（127.0.0.1:8000）...
curl -s -o nul -w "%%{http_code}" http://127.0.0.1:8000/api/health > "%TEMP%\cf_health.txt" 2>nul
set /p HC=<"%TEMP%\cf_health.txt"
del /q "%TEMP%\cf_health.txt" 2>nul

if not "%HC%"=="200" (
  echo.
  echo [警告] 后端没响应（HTTP=%HC%）。隧道会起来，但打开只会看到 502。
  echo         另开一个窗口跑：
  echo             cd /d G:\SCOUTING_SERVE
  echo             python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
  echo.
  choice /c YN /m "仍然继续起隧道吗"
  if errorlevel 2 exit /b 1
) else (
  echo       后端正常。
)

echo.
echo [2/3] 启动隧道，正在申请临时地址（通常 3-10 秒；失败会自动重试）...
echo.

del /q "%LOG%" 2>nul
del /q "%URLFILE%" 2>nul

start "" /b powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$log='%LOG%'; $out='%URLFILE%'; for($i=0;$i -lt 1800;$i++){ Start-Sleep -Milliseconds 500; if(Test-Path $log){ $m=Select-String -Path $log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' -AllMatches -ErrorAction SilentlyContinue | Select-Object -First 1; if($m){ $u=$m.Matches[0].Value; Set-Content -Path $out -Value $u -Encoding ASCII; Write-Host ''; Write-Host '============================================================' -ForegroundColor Green; Write-Host ('  公网地址： ' + $u) -ForegroundColor Green; Write-Host '============================================================' -ForegroundColor Green; Write-Host ''; break } } }"

echo ============================================================
echo  注意：下面这个窗口不能关。关掉隧道就断。
echo  地址出现后会自动写进 deploy\tunnel-url.txt
echo  手机用 4G（关 Wi-Fi）打开地址验证一次。
echo ============================================================
echo.

set "TRY=0"
:tunnel_try
set /a TRY+=1 >nul
del /q "%LOG%" 2>nul

"%CF%" tunnel --url http://127.0.0.1:8000 --logfile "%LOG%" --loglevel info

if not errorlevel 1 goto tunnel_ended
if %TRY% GEQ 8 goto tunnel_gaveup
echo.
echo [重试 %TRY%/8] 这次没申请到地址（Cloudflare 临时 429 限流很常见）。15 秒后再试...
timeout /t 15 /nobreak >nul
goto tunnel_try

:tunnel_gaveup
echo.
echo [失败] 连续 8 次都没申请到临时地址。
echo        别再耗了：改用局域网直连（deploy\start-lan.bat），过几分钟再回来双击本文件。
pause
exit /b 1

:tunnel_ended
echo.
echo 隧道已退出。
pause

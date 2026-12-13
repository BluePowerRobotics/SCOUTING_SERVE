@echo off
chcp 936 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo  SCOUTING_SERVE  -  固定域名隧道（Cloudflare Named Tunnel）
echo  地址：https://%DOMAIN%（域名从 tunnel-domain.local.txt 读取）
echo ============================================================
echo.

set "LOG=%~dp0..\logs\tunnel-named.log"
set "TOKENFILE=%~dp0tunnel-token.local.txt"
set "URLFILE=%~dp0tunnel-url.txt"
rem B1：真实域名不进公开仓库。把域名写在 deploy\tunnel-domain.local.txt（已被 .gitignore 排除）。
set "DOMAINFILE=%~dp0tunnel-domain.local.txt"
set "DOMAIN="
if exist "%DOMAINFILE%" set /p DOMAIN=<"%DOMAINFILE%"
if not defined DOMAIN set "DOMAIN=scouting.example.com"
if "%DOMAIN%"=="scouting.example.com" (
  echo [提示] 还没填隧道域名：在 deploy\tunnel-domain.local.txt 里写一行你的域名
  echo        （例如 scouting.example.com，不带 https://），再重新运行本文件。
  echo.
)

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

rem ---- 读隧道 token ----
rem  token 是凭据，不能进仓库（本仓库公开）。文件名含 .local. 已被 .gitignore 排除。
rem  优先级：环境变量 TUNNEL_TOKEN > deploy\tunnel-token.local.txt
if not defined TUNNEL_TOKEN if exist "%TOKENFILE%" set /p TUNNEL_TOKEN=<"%TOKENFILE%"
if not defined TUNNEL_TOKEN (
  echo.
  echo [错误] 没有隧道 token。
  echo.
  echo  做法（任选一种）：
  echo    1. 新建文件  %TOKENFILE%
  echo       把 token 整行粘进去（eyJ 开头，不要加引号、不要换行）
  echo    2. 或者先设环境变量 TUNNEL_TOKEN 再运行本文件
  echo.
  echo  token 去哪找：Cloudflare 控制台 -^> Zero Trust -^> Networks
  echo               -^> Tunnels -^> 点开这条隧道 -^> Configure -^> 复制 token
  echo.
  pause
  exit /b 1
)
echo token 已读取（内容不显示）

rem ---- 这个程序单独用公共 DNS ----
rem  手机热点（192.168.43.1）解析 *.argotunnel.com 会返回畸形包，导致
rem  "Couldn't resolve SRV record ... no such host"。只给 cloudflared 指定
rem  解析器即可，不动系统 DNS 设置，拔掉热点也不影响这台电脑其他上网。
set "TUNNEL_DNS_RESOLVER_ADDRS=1.1.1.1:53,8.8.8.8:53"

if not exist "%~dp0..\logs" mkdir "%~dp0..\logs"

echo.
echo [1/3] 检查本地后端是否在跑（127.0.0.1:8000）...
curl -s -o nul -w "%%{http_code}" http://127.0.0.1:8000/api/health > "%TEMP%\cf_health.txt" 2>nul
set /p HC=<"%TEMP%\cf_health.txt"
del /q "%TEMP%\cf_health.txt" 2>nul

if not "%HC%"=="200" (
  echo.
  echo [警告] 后端没响应（HTTP=%HC%）。隧道会起来，但打开只会看到 502。
  echo         另开一个窗口跑：
  echo             cd /d G:\SCOUTING_SERVE
  echo             deploy\start.bat
  echo.
  choice /c YN /m "仍然继续起隧道吗"
  if errorlevel 2 exit /b 1
) else (
  echo       后端正常。
)

echo.
> "%URLFILE%" echo https://%DOMAIN%
echo [2/3] 启动隧道（固定域名，不会变；HTTP/2 模式：走 TCP 443，抗抖动）...
echo.
echo ============================================================
echo  注意：下面这个窗口不能关。关掉隧道就断。
echo  地址固定为：https://%DOMAIN%
echo  手机用 4G（关 Wi-Fi）打开一次，确认能进再放心。
echo ============================================================
echo.

set "TRY=0"
:tunnel_try
set /a TRY+=1 >nul

"%CF%" tunnel --protocol http2 --no-autoupdate --loglevel info --logfile "%LOG%" run

rem 走到这里说明隧道进程退出了
if not errorlevel 1 goto tunnel_ended
if %TRY% GEQ 8 goto tunnel_gaveup
echo.
echo [重试 %TRY%/8] 隧道没连上，15 秒后重试...
timeout /t 15 /nobreak >nul
goto tunnel_try

:tunnel_gaveup
echo.
echo [失败] 连续 8 次都没连上。按顺序查：
echo        1. 网络通不通（浏览器能不能打开 baidu.com）
echo        2. token 有没有粘全（一整行，eyJ 开头）
echo        3. 详细日志：logs\tunnel-named.log
echo        4. 实在不行改局域网直连：deploy\start-lan.bat
pause
exit /b 1

:tunnel_ended
echo.
echo 隧道已退出。
pause

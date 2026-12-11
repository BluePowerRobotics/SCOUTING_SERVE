@echo off
chcp 936 >nul
setlocal EnableExtensions
cd /d "%~dp0.."

set "PORT=8000"
set "FW_RULE=SCOUTING_SERVE LAN 8000"

echo ============================================================
echo  SCOUTING_SERVE  -  局域网模式启动（手机可以连）
echo  用途：隧道挂了 / 没外网时，让同一个 Wi-Fi 下的手机直接访问
echo ============================================================
echo.

call "%~dp0_common.bat"
if errorlevel 1 (
  echo.
  pause
  exit /b 1
)

rem ---------------------------------------------------------------------------
rem  1) 自动查本机内网 IP（ipconfig 解析，跳过 127/虚拟网卡，优先有默认网关的网卡）
rem ---------------------------------------------------------------------------
set "LAN_IP="
set "IP_TMP=%TEMP%\scouting_lan_ip.txt"
if not defined TEMP set "IP_TMP=%~dp0lan_ip.tmp"
"%PY%" "%~dp0lan_addr.py" > "%IP_TMP%" 2>nul
if exist "%IP_TMP%" (
  set /p LAN_IP=<"%IP_TMP%"
  del "%IP_TMP%" >nul 2>&1
)

if not defined LAN_IP (
  echo.
  echo [警告] 没查到内网 IP：这台电脑可能没连 Wi-Fi / 网线。
  echo        请先连接场馆 Wi-Fi 再运行本脚本；这次只有本机能访问。
  echo.
  set "LAN_IP=127.0.0.1"
)
set "LAN_URL=http://%LAN_IP%:%PORT%"

rem ---------------------------------------------------------------------------
rem  2) 预放行防火墙 TCP 8000（失败只警告，不中断启动）
rem ---------------------------------------------------------------------------
netsh advfirewall firewall show rule name="%FW_RULE%" >nul 2>&1
if errorlevel 1 (
  netsh advfirewall firewall add rule name="%FW_RULE%" dir=in action=allow protocol=TCP localport=%PORT% >nul 2>&1
  if errorlevel 1 (
    echo [警告] 没能自动添加防火墙规则（多半是没用管理员身份运行）。
    echo        如果手机打不开页面：关掉这个窗口，右键本文件 ^> 以管理员身份运行；
    echo        或手动放行 TCP %PORT%（控制面板 ^> Windows Defender 防火墙 ^> 高级设置）。
    echo.
  ) else (
    echo [防火墙] 已添加放行规则：%FW_RULE%（TCP %PORT% 入站）
    echo.
  )
) else (
  echo [防火墙] 放行规则已存在：%FW_RULE%
  echo.
)

rem ---------------------------------------------------------------------------
rem  3) 把完整地址打成醒目的大字（队员照着敲就能进）
rem ---------------------------------------------------------------------------
echo.
echo ============================================================
echo.
echo         手机请打开：  %LAN_URL%
echo.
echo ============================================================
echo.
echo   （手机和这台电脑要连同一个 Wi-Fi / 局域网；先别关这个黑窗口）
echo.

rem ---------------------------------------------------------------------------
rem  4) 顺手打印二维码（可选：没有二维码库就诚实跳过，不装依赖）
rem ---------------------------------------------------------------------------
"%PY%" "%~dp0lan_addr.py" qr "%LAN_URL%"
if errorlevel 3 (
  echo   [提示] 本机没装二维码库（qrcode / segno），跳过二维码。
  echo          手机请手动输入上面的地址。
  echo.
)

rem ---------------------------------------------------------------------------
rem  5) 启动服务（0.0.0.0 = 局域网内所有设备都能连）
rem ---------------------------------------------------------------------------
if not exist "frontend\dist\index.html" (
  echo [警告] 前端还没构建（frontend\dist\index.html 不存在）：页面会打不开。
  echo        先在 frontend 目录跑一次 npm install ^&^& npm run build。
  echo.
)
echo 本机看报告： http://127.0.0.1:%PORT%/report
echo 接口状态：   http://127.0.0.1:%PORT%/api/health（生产模式默认关闭接口文档）
echo.
echo 正在启动... 这个窗口不能关。按 Ctrl+C 停止。
echo.

"%PY%" -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port %PORT%

rem ---------------------------------------------------------------------------
rem  6) 退出即删防火墙规则：不留长期开着的端口，免得日后忘关（docs/15 C2）
rem ---------------------------------------------------------------------------
netsh advfirewall firewall show rule name="%FW_RULE%" >nul 2>&1
if not errorlevel 1 (
  netsh advfirewall firewall delete rule name="%FW_RULE%" >nul 2>&1
  echo [防火墙] 已删除本次开放的规则 %FW_RULE% 。
)

echo.
echo 服务已退出。如果上面有错误信息，请拍照发给队长；也可以先用 deploy\start.bat 本机应急。
pause
exit /b 0

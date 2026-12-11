@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

echo ============================================================
echo  SCOUTING_SERVE  -  启动服务（仅本机）
echo  手机 / 其它电脑请用：deploy\start-lan.bat
echo ============================================================
echo.

call "%~dp0_common.bat"
if errorlevel 1 (
  echo.
  pause
  exit /b 1
)

echo.
echo [2/2] 启动服务： http://127.0.0.1:8000
echo.
echo   - 报告页      http://127.0.0.1:8000/report
echo   - 队伍列表    http://127.0.0.1:8000/teams
echo   - 接口状态    http://127.0.0.1:8000/api/health（生产模式默认关闭接口文档）
echo.
echo  按 Ctrl+C 停止。这个窗口不能关。
echo.

start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"

%PY% -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000

echo.
echo 服务已退出。
pause

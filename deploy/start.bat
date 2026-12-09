@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

set "APP_ENV=prod"
set "PY=python"

echo ============================================================
echo  SCOUTING_SERVE  -  启动服务
echo  目录：%CD%
echo ============================================================
echo.

%PY% -c "import sys; print('Python', sys.version.split()[0], sys.executable)" 2>nul
if errorlevel 1 (
  echo [错误] 找不到 python。请确认已安装并加入 PATH。
  pause
  exit /b 1
)

echo [1/2] 检查依赖...
%PY% -c "import fastapi, uvicorn" 2>nul
if errorlevel 1 (
  echo       缺少依赖，正在安装（只需一次）...
  %PY% -m pip install --disable-pip-version-check -q -r backend\requirements.txt
  if errorlevel 1 (
    echo [错误] 依赖安装失败。检查网络，或手动运行：
    echo        python -m pip install -r backend\requirements.txt
    pause
    exit /b 1
  )
)

echo [2/2] 启动服务： http://127.0.0.1:8000
echo.
echo   - 报告页      http://127.0.0.1:8000/report
echo   - 队伍列表    http://127.0.0.1:8000/teams
echo   - 接口文档    http://127.0.0.1:8000/docs
echo.
echo  按 Ctrl+C 停止。这个窗口不能关。
echo.

start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"

%PY% -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000

echo.
echo 服务已退出。
pause

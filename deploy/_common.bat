@echo off
chcp 65001 >nul
rem ============================================================================
rem  deploy/_common.bat —— start.bat 与 start-lan.bat 共用的启动前检查
rem
rem  由调用方 call，所以这里不写 setlocal（变量要留给调用方：PY/APP_ENV）。
rem  返回：errorlevel 0 = 可以启动；1 = 环境有问题（已打印原因，调用方负责 pause）
rem ============================================================================

cd /d "%~dp0.."
set "APP_ENV=prod"
if not defined PY set "PY=python"

rem Python 的 stdout 默认跟随系统代码页，会让中文日志在 chcp 65001 下变成乱码。
rem 强制子进程按 UTF-8 输出，与控制台保持一致。
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

echo  目录：%CD%

%PY% -c "import sys; print('Python', sys.version.split()[0], sys.executable)" 2>nul
if errorlevel 1 (
  echo [错误] 找不到 python。请确认已安装 Python 3.11+ 并加入 PATH。
  echo        安装时记得勾选 "Add python.exe to PATH"。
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
    exit /b 1
  )
)

exit /b 0

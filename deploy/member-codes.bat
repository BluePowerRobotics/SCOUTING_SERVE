@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

rem ============================================================================
rem  deploy/member-codes.bat —— 生成/查看队员登录码（双击运行）
rem
rem  码存在 data\identities.json（不进 git）；队员用码登录后身份固定。
rem  丢了码重跑本脚本补看；怀疑泄漏用 --rotate 全部重发。
rem ============================================================================

echo ============================================================
echo   队员登录码（每个人的码单独发给本人）
echo ============================================================
echo.

python scripts\member-codes.py
set "CODE=%errorlevel%"

echo.
pause
exit /b %CODE%

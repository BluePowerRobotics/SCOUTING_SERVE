@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0.."

rem ============================================================================
rem  deploy/set-member-codes.bat -- member passwords: initials + 19725
rem  reads data\members.json (real names, not in git), writes data\identities.json
rem  admin code: admin19725 ; test account uses the shared password (test19725)
rem ============================================================================

echo ============================================================
echo   Member passwords: pinyin initials + 19725
echo ============================================================
echo.

python scripts\set-member-codes.py
set "CODE=%errorlevel%"

echo.
pause
exit /b %CODE%

@echo off
chcp 65001 >nul
setlocal EnableExtensions
title 卸载每小时备份计划任务 - SCOUTING_SERVE

echo ============================================================
echo  SCOUTING_SERVE 每小时备份计划任务 —— 卸载
echo  任务名：SCOUTING_SERVE_BACKUP
echo ============================================================
echo.

set "TASK_NAME=SCOUTING_SERVE_BACKUP"
for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "WRAPPER=%PROJECT_DIR%\deploy\backup-task.local.bat"

echo [1/3] 查询任务是否存在...
schtasks /query /tn "%TASK_NAME%" >nul 2>nul
if errorlevel 1 (
    echo   任务本来就不存在（可能已经卸载过）。
    if exist "%WRAPPER%" (
        del /f /q "%WRAPPER%"
        echo   顺手清理了残留的执行入口：%WRAPPER%
    )
    echo.
    pause
    exit /b 0
)
echo   任务存在。
echo.

echo [2/3] 删除任务...
schtasks /delete /tn "%TASK_NAME%" /f
if errorlevel 1 (
    echo   [错误] 删除失败。请右键"以管理员身份运行"本脚本后重试。
    goto :fail
)
if exist "%WRAPPER%" (
    del /f /q "%WRAPPER%"
    echo   已删除执行入口：%WRAPPER%
) else (
    echo   执行入口本来就不存在（正常）。
)
echo.

echo [3/3] 确认已经删掉...
schtasks /query /tn "%TASK_NAME%" >nul 2>nul
if not errorlevel 1 (
    echo   [错误] 任务仍然存在，删除没有生效。
    goto :fail
)
echo   已卸载：查询不到 %TASK_NAME%。
echo   注意：已经生成的 backups\ 备份不会被删除（这是好事，留着回滚）。
echo.
pause
exit /b 0

:fail
echo.
echo 卸载失败，请按上面的 [错误] 提示处理。
echo.
pause
exit /b 1

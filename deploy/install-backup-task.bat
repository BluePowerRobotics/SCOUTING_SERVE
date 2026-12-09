@echo off
chcp 65001 >nul
setlocal EnableExtensions
title 安装每小时备份计划任务 - SCOUTING_SERVE

echo ============================================================
echo  SCOUTING_SERVE 每小时备份计划任务 —— 安装
echo  任务名：SCOUTING_SERVE_BACKUP
echo  频率：每小时整点；执行：python scripts\backup.py --json
echo ============================================================
echo.

set "TASK_NAME=SCOUTING_SERVE_BACKUP"
for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "BACKUP_SCRIPT=%PROJECT_DIR%\scripts\backup.py"

echo [1/5] 查找 Python 和备份脚本...
set "PYTHON="
for /f "delims=" %%I in ('where python 2^>nul') do if not defined PYTHON set "PYTHON=%%I"
if not defined PYTHON (
    echo   [错误] 找不到 python。请先安装 Python 3.11+，安装时勾选 "Add python.exe to PATH"。
    goto :fail
)
echo   python = %PYTHON%
if not exist "%BACKUP_SCRIPT%" (
    echo   [错误] 找不到备份脚本：%BACKUP_SCRIPT%
    goto :fail
)
echo   脚本   = %BACKUP_SCRIPT%
echo.

echo [2/5] 删除旧任务（幂等：重复运行不会报错）...
schtasks /delete /tn "%TASK_NAME%" /f >nul 2>nul
echo   已清理旧任务（首次安装时本来就没有旧任务，属正常）
echo.

echo [3/5] 生成执行入口并注册每小时任务...
rem schtasks 命令行无法直接指定"工作目录"，而 /tr 里嵌套引号又容易被二次解析出错。
rem 所以这里生成一个 wrapper：先 cd /d 到项目根，再调用 python scripts\backup.py --json。
rem wrapper 文件名带 .local.，已被 .gitignore 排除，不会进仓库；重装会覆盖它。
set "WRAPPER=%PROJECT_DIR%\deploy\backup-task.local.bat"
> "%WRAPPER%" echo @echo off
>> "%WRAPPER%" echo cd /d "%PROJECT_DIR%"
>> "%WRAPPER%" echo "%PYTHON%" "%BACKUP_SCRIPT%" --json
schtasks /create /tn "%TASK_NAME%" /tr "\"%WRAPPER%\"" /sc hourly /mo 1 /st 00:00 /f >nul
if errorlevel 1 (
    echo   [错误] schtasks /create 失败。请右键"以管理员身份运行"本脚本后重试。
    echo         手动排查：schtasks /create /tn "%TASK_NAME%" /tr "\"%WRAPPER%\"" /sc hourly /mo 1 /st 00:00 /f
    goto :fail
)
echo   已注册：%TASK_NAME%
echo   执行入口：%WRAPPER%
echo.

echo [4/5] 查询任务是否真的存在...
schtasks /query /tn "%TASK_NAME%" /fo list
if errorlevel 1 (
    echo   [错误] 查询不到刚注册的任务。
    goto :fail
)
echo.

echo [5/5] 立刻跑一次（不用等下一个整点）...
schtasks /run /tn "%TASK_NAME%"
if errorlevel 1 (
    echo   [错误] 触发任务失败。
    goto :fail
)
rem 等任务跑完：timeout 在"输入被重定向"时会直接失败，ping 最稳（约 6 秒）
ping -n 7 127.0.0.1 >nul
echo.
echo   最新备份目录（%PROJECT_DIR%\backups\）：
set "LATEST="
if exist "%PROJECT_DIR%\backups" (
    for /f "delims=" %%D in ('dir /b /ad /o-n "%PROJECT_DIR%\backups" 2^>nul') do if not defined LATEST set "LATEST=%%D"
)
if defined LATEST (
    echo     %LATEST%   ^<-- 最新
) else (
    echo     （还没有备份目录：任务可能没跑成功。排查：schtasks /query /tn %TASK_NAME% /v /fo list 看"上次运行结果"）
)
echo.
echo 安装完成。之后每小时整点自动备份，本地保留 7 份。
echo 手动备份：python scripts\backup.py      检查新鲜度：python scripts\backup.py --check
echo 卸载：双击 deploy\uninstall-backup-task.bat
echo.
pause
exit /b 0

:fail
echo.
echo 安装失败，任务没有注册成功。请按上面的 [错误] 提示处理后重试。
echo.
pause
exit /b 1

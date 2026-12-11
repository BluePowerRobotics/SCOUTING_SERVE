@echo off
chcp 936 >nul
setlocal EnableExtensions
cd /d "%~dp0.."

rem 收紧运行目录的 NTFS 权限（docs/15 C4）：
rem 数据目录只让本机账号 + SYSTEM + 管理员读，队里其他 Windows 账号 / 来宾读不到。

net session >nul 2>&1
if errorlevel 1 (
  echo [需要管理员] 请右键本文件 ^> 以管理员身份运行。
  pause
  exit /b 1
)

set "RULE_USER=%USERNAME%"
if not defined RULE_USER (
  echo [错误] 读不到当前用户名。
  pause
  exit /b 1
)

for %%D in (data uploads backups logs) do (
  if exist "%%D" (
    icacls "%%D" /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "%RULE_USER%:(OI)(CI)F" /T /C /Q >nul
    if errorlevel 1 (
      echo [失败] %%D 权限没改成功，请拍照发给技术负责人。
    ) else (
      echo [完成] %%D 已收紧（仅 %RULE_USER%、SYSTEM、管理员）。
    )
  ) else (
    echo [跳过] %%D 还不存在（服务第一次启动后会创建）。
  )
)

echo.
echo 完成。以后备份 / 拷数据请用当前账号操作；换账号运行服务需要重跑本脚本。
pause

@echo off
chcp 65001 >nul
setlocal EnableExtensions

if not defined LOCALAPPDATA (
  echo.
  echo [错误] 找不到 LOCALAPPDATA 环境变量。
  echo 请用普通账户从资源管理器双击运行，不要用管理员身份运行。
  echo.
  if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 1
)

cd /d "%~dp0"
if not exist "%~dp0python.exe" (
  echo.
  echo [错误] 没有找到包内 python.exe。
  echo 请把这个 bat 放在 CleanTool-*-embed-win64 目录里运行。
  echo.
  if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 2
)

set "CLEANTOOL_PACKAGED=1"
echo.
echo C 盘清理助手 - 测试期定位并隔离演练文件
echo.
echo 只查找固定的 CleanTool-beta-drill-%COMPUTERNAME%.txt；
echo 生成计划后会要求输入 APPLY 才移入同盘隔离区，可回档。
echo.
"%~dp0python.exe" -m cleantool.test_helper --apply
set "RC=%ERRORLEVEL%"
echo.
if not defined CLEANTOOL_NO_PAUSE pause
exit /b %RC%

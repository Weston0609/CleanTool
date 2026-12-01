@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion

if not defined LOCALAPPDATA (
  echo.
  echo [错误] 找不到 LOCALAPPDATA 环境变量。
  echo 请用普通账户从资源管理器双击运行，不要用管理员身份运行。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 1
)

set "TEMPDIR=%LOCALAPPDATA%\Temp"
if not exist "%TEMPDIR%" mkdir "%TEMPDIR%" >nul 2>&1
if not exist "%TEMPDIR%" (
  echo.
  echo [错误] 无法创建临时目录：
  echo %TEMPDIR%
  echo 请确认当前账户对该目录有写权限。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 2
)

echo.
echo C 盘清理助手 - 生成受控回档演练文件
echo.
echo 这个文件只用于练习“隔离 → 回档”，不会碰你的真实缓存。
echo.

set "ID="
set /p "ID=请输入你的公测编号（例如 p01，直接回车用 p00）: "
if not defined ID set "ID=p00"

set "TESTFILE=%TEMPDIR%\CleanTool-beta-drill-%COMPUTERNAME%.txt"
> "%TESTFILE%" echo CLEANTOOL-BETA-DRILL-2026
if errorlevel 1 (
  echo.
  echo [错误] 写入测试文件失败：
  echo %TESTFILE%
  echo 请把这段文字截图发给运营方。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 3
)

echo.
echo 已生成测试文件：
echo %TESTFILE%
echo 公测编号：!ID!
echo 文件内容固定为：CLEANTOOL-BETA-DRILL-2026
echo.
echo 接下来：
echo 1. 回到工具，清理页，点 P2 只读扫描；
echo 2. 只选中这个文件，生成计划（不移动），确认计划里只有它；
echo 3. 执行计划，到“隔离与回档”页确认状态为 quarantined；
echo 4. 选中它，点“恢复所选（回档）”；
echo 5. 确认原文件回来后，内容仍是 CLEANTOOL-BETA-DRILL-2026；
echo 6. 最后在资源管理器里手动删除这个测试文件。
echo.
if not defined CLEANTOOL_NO_PAUSE pause
exit /b 0

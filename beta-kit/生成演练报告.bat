@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONIOENCODING=utf-8"

set "HERE=%~dp0"
set "PACKAGE="

rem 如果本 bat 已经在包根（同目录有 run-drill.bat），直接用本目录。
rem 这样把工具放进产品包后，测试机解压即可双击，不需要再摆 beta-kit。
if exist "%HERE%run-drill.bat" (
  set "PACKAGE=%HERE%"
  goto :package_found
)

rem 否则在 bat 所在目录及上一级查找解压后的 CleanTool-*-embed-win64
rem 只允许恰好一个，避免用户同时放多个版本时演练到错误的包
set "COUNT=0"
for /d %%D in ("%HERE%CleanTool-*-embed-win64") do set /a COUNT+=1
for /d %%D in ("%HERE%..\CleanTool-*-embed-win64") do set /a COUNT+=1

if "%COUNT%"=="0" (
  echo.
  echo [错误] 没有找到 CleanTool-*-embed-win64 目录。
  echo 请把本 bat 放在解压后的 CleanTool-*-embed-win64 目录旁边，或直接放进该目录。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 2
)

if not "%COUNT%"=="1" (
  echo.
  echo [错误] 找到 %COUNT% 个 CleanTool-*-embed-win64 目录。
  echo 请只保留当前版本，把旧版本移到别的文件夹后再运行。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 4
)

for /d %%D in ("%HERE%CleanTool-*-embed-win64") do set "PACKAGE=%%~fD"
if not defined PACKAGE for /d %%D in ("%HERE%..\CleanTool-*-embed-win64") do set "PACKAGE=%%~fD"

:package_found
for %%I in ("%PACKAGE%") do set "PACKAGE=%%~fI"
if not exist "%PACKAGE%\run-drill.bat" (
  echo.
  echo [错误] 找到了目录，但里面没有 run-drill.bat：
  echo %PACKAGE%
  echo 请确认解压完整，或重新解压。
  echo.
if not defined CLEANTOOL_NO_PAUSE pause
  exit /b 3
)

rem 生成不含计算机名的稳定标签；同一台机器重复运行仍是同一个标签。
set "LABEL="
for /f "usebackq delims=" %%H in (`call "%PACKAGE%\python.exe" "%PACKAGE%\tools\machine_label.py"`) do set "LABEL=%%H"
if not defined LABEL set "LABEL=beta-machine"
set "OUTDIR=%PACKAGE%\reports\drills"
if not exist "%OUTDIR%" mkdir "%OUTDIR%" >nul 2>&1
set "OUT=%OUTDIR%\%LABEL%.json"

echo.
echo C 盘清理助手 - 自动演练报告
echo 包目录: %PACKAGE%
echo 机器标签: %LABEL%
echo 输出文件: %OUT%
echo.
echo 这个演练只操作合成文件，不会碰你的真实缓存。
echo 需要几分钟；请不要关闭窗口。
echo.

call "%PACKAGE%\run-drill.bat" --label "%LABEL%" --out "%OUT%"
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [完成] 演练通过，报告已写入：
  echo %OUT%
  echo 请把这份 JSON 原样发给运营方，不要修改内容或文件名。
) else (
  echo [失败] 演练没有通过，退出码 %RC%。
  echo 请不要清理真实缓存；把窗口截图和 reports\drills 下的 JSON 发给运营方。
  echo 如果 JSON 不存在，只发截图和错误文字。
)
echo.
if not defined CLEANTOOL_NO_PAUSE pause
exit /b %RC%

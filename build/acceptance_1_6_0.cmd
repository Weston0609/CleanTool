@echo off
setlocal
rem CleanTool 1.6.0-p4 real-machine acceptance evidence collector (read-only).
rem Put this file next to CleanTool.bat inside the extracted 1.6.0-p4 package and
rem double-click it, or run: acceptance_1_6_0.cmd
rem It never cleans anything: no --apply, no --confirm, no UAC prompt.
cd /d "%~dp0"
set "OUT=acceptance-%COMPUTERNAME%.txt"
set "PS="%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command"

echo ==== CleanTool 1.6.0-p4 acceptance evidence ==== > "%OUT%"
echo date: %DATE% %TIME% >> "%OUT%"
echo computer: %COMPUTERNAME% >> "%OUT%"
echo user: %USERNAME% >> "%OUT%"
echo localappdata: %LOCALAPPDATA% >> "%OUT%"
echo package dir: %CD% >> "%OUT%"
echo. >> "%OUT%"
ver >> "%OUT%" 2>&1
"%SystemRoot%\System32\whoami.exe" /groups | findstr /i "S-1-16" >> "%OUT%" 2>&1
echo. >> "%OUT%"

echo [1/9] package hash check (SHA256SUMS.txt) ...
%PS% "$bad=0;$n=0; Get-Content -LiteralPath 'SHA256SUMS.txt' -Encoding UTF8 | %% { $p=$_.Split('  ',2); if($p.Count -eq 2){ $n++; try { $h=(Get-FileHash -Algorithm SHA256 -LiteralPath $p[1].Trim()).Hash.ToLower() } catch { $h='error' }; if($h -ne $p[0].Trim().ToLower()){ $bad++; Write-Output ('MISMATCH '+$p[1]) } } }; Write-Output ('files=' + $n + ' bad=' + $bad)" >> "%OUT%" 2>&1

echo [2/9] version ...
call CleanTool.bat --version >> "%OUT%" 2>&1

echo [3/9] selfcheck ...
call CleanTool.bat selfcheck >> "%OUT%" 2>&1

echo [4/9] yellow policy (expect entries=6) ...
call CleanTool.bat p321-status --json >> "%OUT%" 2>&1

echo [5/9] P3.4 store status + route map ...
call CleanTool.bat p324-status --manager pnpm --json >> "%OUT%" 2>&1
call CleanTool.bat p324-map --json > "p324-map-%COMPUTERNAME%.json" 2>&1
%PS% "$j=Get-Content -LiteralPath ('p324-map-%COMPUTERNAME%.json') -Encoding UTF8 -Raw | ConvertFrom-Json; $c=$j.coverage; $parts = @($c.counts.PSObject.Properties | %% { $_.Name + ':' + $_.Value }); Write-Output ('coverage_total=' + $c.total + ' counts=' + ($parts -join ','))" >> "%OUT%" 2>&1

echo [6/9] P4 waterline (read-only) ...
call CleanTool.bat p4-watermark --json >> "%OUT%" 2>&1

echo [7/9] full report export ...
call CleanTool.bat report --out "acceptance-report-%COMPUTERNAME%.md" >> "%OUT%" 2>&1

echo [8/9] diagnostics (desensitized JSON) ...
call CleanTool.bat diagnostics --out "acceptance-diag-%COMPUTERNAME%.json" --json >> "%OUT%" 2>&1

echo [9/9] disk / UAC ...
python.exe -c "import shutil; from cleantool.p3 import system_drive_root; d=system_drive_root(); u=shutil.disk_usage(d); print('drive=',d,'free_bytes=',u.free,'total_bytes=',u.total,'used_bytes=',u.used)" >> "%OUT%" 2>&1
%PS% "Write-Output ('uac_consentpromptbehavioradmin=' + (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name ConsentPromptBehaviorAdmin -ErrorAction SilentlyContinue).ConsentPromptBehaviorAdmin)" >> "%OUT%" 2>&1

echo. >> "%OUT%"
echo ---- manual steps this script does NOT do (need a human) ---- >> "%OUT%"
echo A. GUI: run 启动.bat, check 18 tabs, one scan, P4 waterline, P3.4 page, close. >> "%OUT%"
echo B. DO: CleanTool.bat p323-clean --apply --confirm DELIVERY_OPTIMIZATION_CACHE --wait with Yes, then again with No. >> "%OUT%"
echo C. pnpm/yarn/scoop: only if installed; see ACCEPTANCE.md section C. >> "%OUT%"
echo D. second machine + Authenticode code signing (tools/sign_release.py). >> "%OUT%"

echo wrote: %CD%\%OUT%
echo Evidence file: %CD%\%OUT%
echo.
pause

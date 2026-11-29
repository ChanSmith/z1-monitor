@echo off
cd /d "%~dp0"

echo Stopping any running Z1 Monitor server on port 8421...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$conns = Get-NetTCPConnection -LocalPort 8421 -State Listen -ErrorAction SilentlyContinue; " ^
  "foreach ($c in $conns) { " ^
  "  $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess) -ErrorAction SilentlyContinue; " ^
  "  if ($p) { " ^
  "    $parent = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p.ParentProcessId) -ErrorAction SilentlyContinue; " ^
  "    if ($parent -and $parent.Name -match 'python' -and $parent.CommandLine -match 'run\.py') { Stop-Process -Id $parent.ProcessId -Force -ErrorAction SilentlyContinue }; " ^
  "    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue " ^
  "  } " ^
  "}"

timeout /t 1 /nobreak >nul
echo Starting Z1 Monitor on LAN (0.0.0.0:8421, auto-reload enabled)...
if exist ".venv\Scripts\python.exe" (
  start "Z1 Monitor Server (LAN :8421)" cmd /k "cd /d ""%~dp0"" && .\.venv\Scripts\python.exe run.py --host 0.0.0.0 --reload --no-browser %*"
) else (
  start "Z1 Monitor Server (LAN :8421)" cmd /k "cd /d ""%~dp0"" && python run.py --host 0.0.0.0 --reload --no-browser %*"
)

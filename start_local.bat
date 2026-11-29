@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  .\.venv\Scripts\python.exe run.py --host 127.0.0.1 --no-tls %*
) else (
  python run.py --host 127.0.0.1 --no-tls %*
)
pause

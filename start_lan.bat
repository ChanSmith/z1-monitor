@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  .\.venv\Scripts\python.exe run.py --host 0.0.0.0 %*
) else (
  python run.py --host 0.0.0.0 %*
)
pause

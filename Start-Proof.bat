@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run py -3.12 run_proof.py --install first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" run_proof.py
if errorlevel 1 pause

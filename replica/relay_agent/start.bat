@echo off
cd /d "%~dp0"
if exist tvk-relay.exe (
  tvk-relay.exe --config config.json
  exit /b
)
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 exit /b 1
)
if not exist ".venv\relay-ready-v3" (
  "%~dp0.venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 exit /b 1
  echo ready>.venv\relay-ready-v3
)
"%~dp0.venv\Scripts\python.exe" agent.py --config config.json

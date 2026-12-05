@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment and installing dependencies...
  python -m venv .venv
  if errorlevel 1 exit /b 1
  .venv\Scripts\pip.exe install -r requirements.txt
  if errorlevel 1 exit /b 1
  .venv\Scripts\playwright.exe install chromium
  if errorlevel 1 exit /b 1
)

echo Starting SiteSentinel QA (http://127.0.0.1:8000) and Demo Site (http://127.0.0.1:8001)...
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

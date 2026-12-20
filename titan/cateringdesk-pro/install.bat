@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.11 or newer is required: https://www.python.org/downloads/ & pause & exit /b 1)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (echo Python 3.11 or newer is required. Found: & python --version & pause & exit /b 1)
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 (echo Failed to create the virtual environment. & pause & exit /b 1)
)
rem No downloads and no pip upgrade: CateringDesk Pro uses only the
rem Python standard library and runs from the src folder via
rem launcher.py, so installation works fully offline.
".venv\Scripts\python.exe" launcher.py --help >nul
if errorlevel 1 (echo Installation check failed. See the error above. & pause & exit /b 1)
echo Installed. Run run.bat to start the dashboard.
pause

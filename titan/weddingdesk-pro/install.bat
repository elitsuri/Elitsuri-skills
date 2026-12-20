@echo off
setlocal
cd /d "%~dp0"
rem Prefer the py launcher: stock Windows "python" may be the
rem Microsoft Store stub, which is not a real interpreter.
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul || (echo Python 3.11 or newer is required: https://www.python.org/downloads/ & pause & exit /b 1)
  python -c "import sys; sys.exit(1 if 'WindowsApps' in sys.executable else 0)" 2>nul
  if errorlevel 1 (echo The "python" command points at the Microsoft Store stub, not a real Python. Install Python from https://www.python.org/downloads/ and tick "py launcher", then run install.bat again. & pause & exit /b 1)
  set "PY=python"
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (echo Python 3.11 or newer is required. Found: & %PY% --version & pause & exit /b 1)
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 (echo Failed to create the virtual environment. & pause & exit /b 1)
)
rem No downloads and no pip upgrade: WeddingDesk Pro uses only the
rem Python standard library and runs from the src folder via
rem launcher.py, so installation works fully offline.
".venv\Scripts\python.exe" launcher.py --help >nul
if errorlevel 1 (echo Installation check failed. See the error above. & pause & exit /b 1)
echo Installed. Run run.bat to start the dashboard.
pause

@echo off
setlocal
cd /d "%~dp0"
rem No arguments: start the dashboard and open it in the browser.
rem With arguments: pass them to the CLI (e.g. run.bat report summary)
rem and return its exit code without pausing, so scripts can use it.
rem Prefer the venv from install.bat, then the py launcher: stock
rem Windows "python" may be the Microsoft Store stub, not a real
rem interpreter, so it is only used after checking it is real.
set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY="%~dp0.venv\Scripts\python.exe""
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  where python >nul 2>nul || (echo Python 3.11 or newer is required: https://www.python.org/downloads/ & pause & exit /b 1)
  python -c "import sys; sys.exit(1 if 'WindowsApps' in sys.executable else 0)" 2>nul
  if errorlevel 1 (echo The "python" command points at the Microsoft Store stub, not a real Python. Install Python from https://www.python.org/downloads/ and tick "py launcher", then run install.bat. & pause & exit /b 1)
  set "PY=python"
)
if "%~1"=="" (
  %PY% "%~dp0launcher.py" serve --open
) else (
  %PY% "%~dp0launcher.py" %*
)
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo LaundryDesk Pro exited with an error. See the message above.
  if "%~1"=="" pause
)
exit /b %EXIT_CODE%

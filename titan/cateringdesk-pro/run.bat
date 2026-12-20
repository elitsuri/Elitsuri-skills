@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" ("%~dp0.venv\Scripts\python.exe" "%~dp0launcher.py" %*) else (python "%~dp0launcher.py" %*)
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo CateringDesk Pro exited with an error. See the message above.
  pause
)
exit /b %EXIT_CODE%

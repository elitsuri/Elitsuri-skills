@echo off
setlocal
cd /d "%~dp0"
rem No arguments: start the dashboard and open it in the browser.
rem With arguments: pass them to the CLI (e.g. run.bat report summary)
rem and return its exit code without pausing, so scripts can use it.
if "%~1"=="" (
  if exist "%~dp0.venv\Scripts\python.exe" ("%~dp0.venv\Scripts\python.exe" "%~dp0launcher.py" serve --open) else (python "%~dp0launcher.py" serve --open)
) else (
  if exist "%~dp0.venv\Scripts\python.exe" ("%~dp0.venv\Scripts\python.exe" "%~dp0launcher.py" %*) else (python "%~dp0launcher.py" %*)
)
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo WeddingDesk Pro exited with an error. See the message above.
  if "%~1"=="" pause
)
exit /b %EXIT_CODE%

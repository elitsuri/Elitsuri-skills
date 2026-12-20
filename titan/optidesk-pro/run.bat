@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" ("%~dp0.venv\Scripts\python.exe" "%~dp0launcher.py" %*) else (python "%~dp0launcher.py" %*)
if errorlevel 1 echo OptiDesk Pro exited with an error. See the message above.
pause

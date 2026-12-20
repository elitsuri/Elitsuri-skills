@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.11+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
python -m venv .venv
if errorlevel 1 (echo Failed to create the virtual environment. & pause & exit /b 1)
call .venv\Scripts\activate.bat
if errorlevel 1 (echo Failed to activate the virtual environment. & pause & exit /b 1)
python -m pip install --upgrade pip
if errorlevel 1 (echo Failed to upgrade pip. & pause & exit /b 1)
python -m pip install .
if errorlevel 1 (echo Install failed. See the error above. & pause & exit /b 1)
echo Installed. Run run.bat to start.
pause

@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.11+ is required & pause & exit /b 1)
rem Optional: builds a standalone EXE with PyInstaller. This step
rem needs internet access to download PyInstaller; FloristDesk Pro
rem itself ships as source and runs without any EXE.
python -m pip install --upgrade pyinstaller
if errorlevel 1 (echo Failed to install PyInstaller. & pause & exit /b 1)
python -m pip install .
if errorlevel 1 (echo Install failed. See the error above. & pause & exit /b 1)
python -m PyInstaller --onefile --name floristdesk-pro launcher.py
if errorlevel 1 (echo EXE build failed. See the error above. & pause & exit /b 1)
echo EXE created at dist\floristdesk-pro.exe
pause

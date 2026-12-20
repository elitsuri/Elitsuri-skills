@echo off
setlocal
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul || (echo Python 3.11+ is required & pause & exit /b 1)
  set "PY=python"
)
rem Optional: builds a standalone EXE with PyInstaller inside a local
rem .venv, so nothing is installed into the system Python. This step
rem needs internet access to download PyInstaller; WeddingDesk Pro
rem itself ships as source and runs without any EXE.
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 (echo Failed to create the virtual environment. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m pip install pyinstaller==6.11.1
if errorlevel 1 (echo Failed to install PyInstaller. & pause & exit /b 1)
rem No "pip install .": its build isolation would download setuptools.
rem PyInstaller bundles src\ directly via --paths, and the demo data
rem via --add-data (the CLI finds it through sys._MEIPASS).
".venv\Scripts\python.exe" -m PyInstaller --onefile --name weddingdesk-pro --paths src --add-data "examples\demo-data.json;examples" launcher.py
if errorlevel 1 (echo EXE build failed. See the error above. & pause & exit /b 1)
echo EXE created at dist\weddingdesk-pro.exe
pause

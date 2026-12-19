@echo off
setlocal
where python >nul 2>nul || (echo Python 3.11+ is required & pause & exit /b 1)
python -m pip install --upgrade pyinstaller
python -m pip install .
python -m PyInstaller --onefile --name lawdesk-pro launcher.py
echo EXE created at dist\lawdesk-pro.exe
pause

@echo off
setlocal
if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe launcher.py %*) else (python launcher.py %*)
pause

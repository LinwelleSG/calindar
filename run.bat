@echo off
title Calindar
set PYTHON_EXE=.venv\Scripts\python.exe
if not exist "%PYTHON_EXE%" set PYTHON_EXE=python

echo Starting Calindar on http://127.0.0.1:5000 ...
start "" cmd /c "timeout /t 2 /nobreak >nul 2>&1 && start http://127.0.0.1:5000"
"%PYTHON_EXE%" app.py

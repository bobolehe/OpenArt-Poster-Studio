@echo off
cd /d "%~dp0"
python run.py sync --source all
if errorlevel 1 pause

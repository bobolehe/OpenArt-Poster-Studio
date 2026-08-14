@echo off
title OpenArt Poster Studio - Shared
cd /d "%~dp0"
python studio.py --host 0.0.0.0 --no-browser
if errorlevel 1 pause

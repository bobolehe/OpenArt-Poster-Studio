@echo off
title OpenArt Poster Studio
cd /d "%~dp0"
python studio.py
if errorlevel 1 pause

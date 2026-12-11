@echo off
title Advance Inventory Management System - local test
cd /d "%~dp0"
set PY=
python --version >nul 2>&1 && set PY=python
if not defined PY py --version >nul 2>&1 && set PY=py
if not defined PY (echo Python is not installed. See SETUP_GUIDE.txt, Part A. & pause & exit /b 1)
if not exist .env copy .env.example .env >nul
echo Installing packages (first time takes a minute)...
%PY% -m pip install -q -r requirements.txt
echo.
echo Open this in Chrome:  http://127.0.0.1:5000
echo Login: admin / the ADMIN_PASSWORD written in the .env file
echo Close this window to stop.
%PY% app.py
pause

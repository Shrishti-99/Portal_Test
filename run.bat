@echo off
title Mazda Portal Comparison Agent
echo ========================================================
echo Starting Mazda Portal Comparison Agent Web Dashboard...
echo ========================================================
echo.
echo Dashboard URL: http://127.0.0.1:8080
echo.
cd /d "%~dp0"
py -3.12 app.py
pause

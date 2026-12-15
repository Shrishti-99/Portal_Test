@echo off
title Mazda Portal Comparison Agent
echo ========================================================
echo Starting Mazda Portal Comparison Agent Web Dashboard...
echo ========================================================
echo.
echo The dashboard URL is printed below (first free port from 8110).
echo.
cd /d "%~dp0"
py -3.12 app.py
pause

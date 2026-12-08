@echo off
REM Starts StockBot (port 8300) in a visible window.
cd /d "%~dp0"
python server.py
pause

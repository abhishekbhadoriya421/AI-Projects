@echo off
REM Starts AI Tuition (port 8400) in a visible window.
cd /d "%~dp0"
python server.py
pause

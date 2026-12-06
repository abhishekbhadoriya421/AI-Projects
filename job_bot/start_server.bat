@echo off
REM Starts the JobBot server with a visible window (shows the QR code to connect your phone).
cd /d "%~dp0"
python server.py
pause

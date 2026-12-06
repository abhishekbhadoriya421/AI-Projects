@echo off
REM Starts Work Anywhere (port 8200) with a visible window that shows the QR code for your phone.
cd /d "%~dp0"
python server.py
pause

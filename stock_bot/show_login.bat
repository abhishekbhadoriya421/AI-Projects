@echo off
REM Shows the QR code + login link for your phone.
cd /d "%~dp0"
python server.py --login
pause

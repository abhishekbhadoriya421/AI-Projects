@echo off
REM Shows the QR code + login link + access key for your phone.
cd /d "%~dp0"
python server.py --login
pause

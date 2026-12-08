@echo off
REM Shows the QR code and login link for your phone (the access key is never written to a log).
cd /d "%~dp0"
python server.py --login
pause

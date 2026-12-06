@echo off
REM Read-only live view of everything JobBot does (searches, AI calls, applications, your approvals).
REM The server must be running (start_server.bat). Close this window any time: nothing stops.
cd /d "%~dp0"
python worker.py --watch
pause

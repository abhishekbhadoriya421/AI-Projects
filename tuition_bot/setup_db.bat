@echo off
REM One-time MySQL setup (asks for your MySQL root password; it is not saved).
cd /d "%~dp0"
python setup_db.py
pause

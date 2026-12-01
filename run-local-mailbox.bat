@echo off
rem Starts the local mailbox: SMTP on 127.0.0.1:1025, inbox at http://127.0.0.1:8025
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The .venv folder is missing. Run run-app.bat once first.
  exit /b 1
)
start "" http://127.0.0.1:8025
".venv\Scripts\python.exe" tools\local_mailbox.py

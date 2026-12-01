@echo off
rem Starts the Login Alert Service with the application's virtual environment.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The .venv folder is missing. Run run-app.bat once first.
  exit /b 1
)
".venv\Scripts\python.exe" -m login_alert_service %*

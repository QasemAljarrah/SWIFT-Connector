@echo off
rem SWIFT Database Transfer Wizard - double-click to start.
rem Clear PSModulePath so Windows PowerShell 5.1 uses its own modules even when
rem started from a PowerShell 7 window.
set "PSModulePath="
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File "%~dp0SWIFT-Database-Wizard.ps1"

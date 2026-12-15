@echo off
REM Double-click to install DJ Track Tool (runs setup\setup-windows.ps1)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\setup-windows.ps1"
pause

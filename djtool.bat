@echo off
REM DJ Track Tool launcher (runs inside WSL).
REM   djtool.bat get "https://youtu.be/..."      find + download + check + analyze + tag
REM   djtool.bat analyze "D:\Music\New"          analyze files you already have
REM   djtool.bat export                          rewrite Rekordbox/Traktor/Serato/Engine data
REM Double-click it to open the app window.
setlocal
set "DISTRO=Ubuntu"
if exist "%~dp0wsl-distro.txt" set /p DISTRO=<"%~dp0wsl-distro.txt"

if not "%~1"=="" (
    wsl.exe -d %DISTRO% --cd "%~dp0." -e bash ./run.sh %*
    exit /b %ERRORLEVEL%
)

start "DJ Track Tool" /min wsl.exe -d %DISTRO% --cd "%~dp0." -e bash ./run.sh ui

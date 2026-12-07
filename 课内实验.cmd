@echo off
setlocal
cd /d "%~dp0"
if not exist "runtime\python.exe" (
    echo Please run setup.ps1 or use the course portable package.
    pause
    exit /b 1
)
"runtime\python.exe" -E -s -X utf8 "%~dp0run.py" --course %*
if errorlevel 1 pause

@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Run setup.cmd first.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0launch.py" %*
set "REMOTE_RESULT=%ERRORLEVEL%"
if not "%REMOTE_RESULT%"=="0" pause
exit /b %REMOTE_RESULT%

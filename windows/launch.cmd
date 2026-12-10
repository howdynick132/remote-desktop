@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -UpdateOnly
    if errorlevel 1 exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0launch.py" %*
set "REMOTE_RESULT=%ERRORLEVEL%"
if not "%REMOTE_RESULT%"=="0" pause
exit /b %REMOTE_RESULT%

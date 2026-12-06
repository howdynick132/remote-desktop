@echo off
setlocal
cd /d "%~dp0"
set "SETUP_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if exist "%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe" set "SETUP_POWERSHELL=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
"%SETUP_POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
set "SETUP_RESULT=%ERRORLEVEL%"
if not "%SETUP_RESULT%"=="0" echo Setup did not finish. Read the message above, then run setup.cmd again.
rem Only hold the window open after a double-click; from a Command Prompt just return.
if not defined SETUP_NO_PAUSE echo %cmdcmdline% | find /i "setup.cmd" >nul && pause
exit /b %SETUP_RESULT%

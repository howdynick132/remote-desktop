@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0windows\.venv\Scripts\python.exe" (
    >&2 echo Remote Desktop's private Python is missing. Run setup.cmd from the repository root.
    exit /b 1
)
"%~dp0windows\.venv\Scripts\python.exe" "%~dp0windows\launch.py" %*
exit /b %ERRORLEVEL%

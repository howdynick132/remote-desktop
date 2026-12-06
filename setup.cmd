@echo off
rem Friend entry point: after "git clone" and "cd remote-desktop", run:  setup
rem Installs everything for the Windows remote desktop and creates the "remote" command.
call "%~dp0windows\setup.cmd" %*
exit /b %ERRORLEVEL%

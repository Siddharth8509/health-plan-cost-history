@echo off
rem Starts run.ps1 also where Windows does not allow scripts by default. Changes no setting: it counts for this one run.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
exit /b %ERRORLEVEL%

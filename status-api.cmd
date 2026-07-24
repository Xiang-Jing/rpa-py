@echo off
setlocal
"%~dp0app\RpaApi.exe" status --config "%~dp0config\rpa_api.json"
set "exit_code=%errorlevel%"
pause
exit /b %exit_code%

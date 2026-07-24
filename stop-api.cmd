@echo off
setlocal
"%~dp0app\RpaApi.exe" stop --config "%~dp0config\rpa_api.json"
set "exit_code=%errorlevel%"
if not "%exit_code%"=="0" pause
exit /b %exit_code%

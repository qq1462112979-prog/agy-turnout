@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%..\server\ctl.py" %*
exit /b %ERRORLEVEL%

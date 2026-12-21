@echo off
setlocal EnableExtensions
set "SCRIPT_DIR=%~dp0"
set "ROOT_DIR=%SCRIPT_DIR%.."
set "PYTHONPATH=%ROOT_DIR%;%PYTHONPATH%"
set "PY_CMD="
set "PY_ARGS="

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PY_CMD=python"
  goto :run
)

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PY_CMD=py"
  set "PY_ARGS=-3"
  goto :run
)

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PY_CMD=python3"
  goto :run
)

echo [turnoutctl] Error: Python 3.10+ was not found via "python", "py -3", or "python3". Please install Python 3.10 or newer and ensure it is on PATH. 1>&2
exit /b 9009

:run
%PY_CMD% %PY_ARGS% -m server.ctl %*
exit /b %ERRORLEVEL%

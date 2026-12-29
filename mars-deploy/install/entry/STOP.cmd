@echo off
setlocal
if not exist "%~dp0runtime\python\python.exe" (
  echo MARS is not running from this folder.
  exit /b 0
)
"%~dp0runtime\python\python.exe" -X utf8 -I "%~dp0code\mars-deploy\install\run.py" stop
if not errorlevel 1 exit /b 0
pause
exit /b 1

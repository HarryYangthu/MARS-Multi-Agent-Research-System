@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
if not defined LOCALAPPDATA goto failed
set "BUNDLE=%~dp0"
set "BASE=%LOCALAPPDATA%\MARS\py-@PYID@"
set "PY=%BASE%\python\python.exe"
if not exist "%BUNDLE%..\MARS-Code\mars-deploy\install\install.py" (
  echo Expected MARS-Code next to bundle. Clone or unpack the platform first.
  exit /b 1
)
if exist "%PY%" if exist "%BASE%\ready.txt" goto launch
set "MARS_PY_ARCHIVE=%BUNDLE%python.tar.gz"
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "if ((Get-FileHash -LiteralPath $env:MARS_PY_ARCHIVE -Algorithm SHA256 -ErrorAction Stop).Hash -ne '@PYSHA@') {exit 1}" || goto failed
if not exist "%BASE%\" mkdir "%BASE%" || goto failed
tar.exe -xzf "%MARS_PY_ARCHIVE%" -C "%BASE%" || goto failed
if not exist "%PY%" goto failed
"%PY%" -I -B -c "import sys,venv,ensurepip; assert sys.maxsize > 2**32" || goto failed
echo ready>"%BASE%\ready.txt"
:launch
"%PY%" -I -B -X utf8 "%BUNDLE%launcher.py" %*
exit /b %errorlevel%
:failed
echo Cannot unpack or verify the x64 Python runtime. Check the bundle, tar.exe, PowerShell and write permissions.
exit /b 1

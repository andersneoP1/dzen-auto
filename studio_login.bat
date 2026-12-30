@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "CHECK="
if not "%~2"=="" goto usage
if /I "%~1"=="--check" set "CHECK=--check"
if not "%~1"=="" if not defined CHECK goto usage
if not exist ".venv\Scripts\python.exe" (
  echo Run studio_install.bat first.
  popd
  if not defined DZEN_NO_PAUSE pause
  exit /b 1
)
".venv\Scripts\python.exe" -m dzen.studio login %CHECK%
set "RC=%ERRORLEVEL%"
popd
if not defined DZEN_NO_PAUSE pause
exit /b %RC%

:usage
echo Usage: studio_login.bat [--check]
popd
exit /b 2

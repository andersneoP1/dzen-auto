@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
if not "%~1"=="" (
  echo Usage: setup_telegram.bat
  popd
  exit /b 2
)
if not exist ".venv\Scripts\python.exe" (
  echo Run install.bat first.
  popd
  exit /b 1
)
".venv\Scripts\python.exe" -m dzen.control.setup
set "RC=%ERRORLEVEL%"
popd
if not defined DZEN_NO_PAUSE pause
exit /b %RC%

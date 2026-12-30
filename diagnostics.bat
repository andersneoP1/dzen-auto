@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
if not exist ".venv\Scripts\python.exe" (
  echo Run install.bat first.
  popd
  exit /b 1
)
if not "%~2"=="" (
  echo Usage: diagnostics.bat [--demo]
  popd
  exit /b 2
)
set "MODE="
if /I "%~1"=="--demo" set "MODE=--demo"
if not "%~1"=="" if not defined MODE (
  echo Usage: diagnostics.bat [--demo]
  popd
  exit /b 2
)
".venv\Scripts\python.exe" -m dzen.runtime %MODE% diagnostics
set "RC=%ERRORLEVEL%"
popd
if not defined DZEN_NO_PAUSE pause
exit /b %RC%

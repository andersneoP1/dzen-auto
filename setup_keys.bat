@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
if not "%~1"=="" (
  echo Usage: setup_keys.bat
  popd
  exit /b 2
)
if not exist ".venv\Scripts\pythonw.exe" (
  call "%~dp0install.bat"
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" -c "import tkinter, aiogram, dzen.setup_keys"
if errorlevel 1 goto fail
start "" ".venv\Scripts\pythonw.exe" -m dzen.setup_keys
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:fail
echo Run install.bat with Python 3.13 and Tcl/Tk first.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 1

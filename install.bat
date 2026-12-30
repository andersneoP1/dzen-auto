@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
if not "%~1"=="" (
  echo Usage: install.bat
  popd
  exit /b 2
)
if not exist ".venv\Scripts\python.exe" (
  py -3.13 -m venv .venv
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,13) and sys.prefix!=sys.base_prefix else 1)"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 goto failed
echo Dzen Auto installed. Run first_start.bat to configure services.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 0

:failed
echo Installation failed. Check Python 3.13 and the local .venv folder.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 1

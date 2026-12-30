@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
if not "%~1"=="" (
  echo Usage: studio_check.bat
  popd
  exit /b 2
)
if not exist ".venv\Scripts\python.exe" goto failed
".venv\Scripts\python.exe" -m dzen demo
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m dzen.studio check --demo --screenshots
if errorlevel 1 goto failed
echo Offline rehearsal only. No draft was sent to Dzen.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 0

:failed
echo Check Python 3.13, studio_install.bat and the local rehearsal files.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 1

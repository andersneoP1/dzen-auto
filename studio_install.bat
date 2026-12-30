@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
if not "%~1"=="" (
  echo Usage: studio_install.bat
  popd
  exit /b 2
)
setlocal
set "DZEN_NO_PAUSE=1"
call "%~dp0install.bat"
if errorlevel 1 (
  endlocal
  goto failed
)
endlocal
".venv\Scripts\python.exe" -m pip install -r requirements-playwright.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 goto failed
echo Chromium installed. Use studio_check.bat for an offline rehearsal.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 0

:failed
echo Installation failed. Check Python 3.13, disk space and network access.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 1

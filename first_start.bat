@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
if not "%~2"=="" goto usage
if /I "%~1"=="--check" goto check
if not "%~1"=="" goto usage
setlocal
set "DZEN_NO_PAUSE=1"
call "%~dp0install.bat"
if errorlevel 1 (
  endlocal
  goto failed
)
endlocal
".venv\Scripts\python.exe" -m dzen.first_run
if errorlevel 1 goto failed
popd
exit /b 0

:check
if not exist ".venv\Scripts\python.exe" goto failed
".venv\Scripts\python.exe" -m dzen.first_run --check
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:usage
echo Usage: first_start.bat [--check]
popd
exit /b 2

:failed
echo Check Python 3.13 with Tcl/Tk, dependencies and write access.
popd
if not defined DZEN_NO_PAUSE pause
exit /b 1

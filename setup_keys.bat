@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  py -3.13 -m venv .venv || goto fail
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
)
start "" ".venv\Scripts\pythonw.exe" -m dzen.setup_keys
exit /b
:fail
echo Install Python 3.13 with Tk and dependencies from requirements.txt.
pause
exit /b 1

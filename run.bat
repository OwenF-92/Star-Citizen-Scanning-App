@echo off
rem First run: creates a virtual environment and installs the requirements.
rem Later runs: starts the overlay with no console window.
setlocal
cd /d "%~dp0"

if exist ".venv\installed.ok" goto start

set "PY="
for %%V in (3.12 3.11 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    echo Python 3.10, 3.11 or 3.12 was not found.
    echo Run this command, then start run.bat again:
    echo   winget install -e --id Python.Python.3.12
    pause
    exit /b 1
)

echo Setting up with %PY% ...
%PY% -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
echo ok> ".venv\installed.ok"

:start
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:failed
echo.
echo Setup failed. See the messages above.
pause
exit /b 1

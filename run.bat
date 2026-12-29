@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || python -m venv .venv || goto :fail
  .venv\Scripts\python -m pip install -r requirements.txt || goto :fail
)
start "" http://127.0.0.1:8000
.venv\Scripts\python -m otc_agent run
goto :eof
:fail
echo Setup failed. Install Python 3.11 or newer from python.org, delete the .venv folder and try again.
pause

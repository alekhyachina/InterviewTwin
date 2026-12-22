@echo off
set "PY=%USERPROFILE%\.venvs\interview-twin\Scripts\python.exe"
if not exist "%PY%" (
    echo Setting up the Python environment (one time^)...
    python -m venv "%USERPROFILE%\.venvs\interview-twin"
)
"%PY%" "%~dp0interview_twin_live.py" %*

# Starts Interview Twin with the Python environment that has its packages.
# Examples:
#   .\run.ps1
#   .\run.ps1 --role "Software Engineer" --resume "C:\Users\me\Documents\resume.pdf"
#   .\run.ps1 --list-devices
$python = Join-Path $HOME ".venvs\interview-twin\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Setting up the Python environment (one time)..."
    python -m venv (Join-Path $HOME ".venvs\interview-twin")
    & $python -m pip install -q gradium anthropic numpy requests sounddevice pypdf python-docx
}
& $python (Join-Path $PSScriptRoot "interview_twin_live.py") @args

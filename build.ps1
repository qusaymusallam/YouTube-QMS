# YouTube QMS builder launcher (Windows PowerShell).
# Usage:  .\build.ps1            (extra arguments are passed to build.py)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 build.py @args
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python build.py @args
} else {
    Write-Error "Python 3.9+ is required: https://www.python.org/downloads/ (tick 'Add python.exe to PATH')"
    exit 1
}
exit $LASTEXITCODE

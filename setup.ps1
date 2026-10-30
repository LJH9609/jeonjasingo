$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python virtual environment.' }
}
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
# 실제 홈택스·위택스 실행은 시스템 Python(py)과 Node로 한다.
py -3 -m pip install -r requirements-browser.txt
if ($LASTEXITCODE -ne 0) { throw 'Browser dependency installation failed.' }
npm ci --prefix wetax
if ($LASTEXITCODE -ne 0) { throw 'wetax npm install failed.' }
& '.\.venv\Scripts\python.exe' main.py --self-test
if ($LASTEXITCODE -ne 0) { throw 'Validation failed.' }
Write-Host 'Ready. Double-click the .cmd launcher or run.pyw to start.'

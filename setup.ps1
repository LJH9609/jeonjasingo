$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python virtual environment.' }
}
# 화면(requirements.txt)과 홈택스·위택스 브라우저 조작(requirements-browser.txt)을 모두 이 폴더의 .venv에 설치한다.
# PC의 기본 파이썬(py)에는 아무것도 설치하지 않는다(runtime_env.py가 .venv만 쓴다).
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt -r requirements-browser.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
npm ci --prefix wetax
if ($LASTEXITCODE -ne 0) { throw 'wetax npm install failed.' }
& '.\.venv\Scripts\python.exe' main.py --self-test
if ($LASTEXITCODE -ne 0) { throw 'Validation failed.' }
Write-Host 'Ready. Double-click the .cmd launcher or run.pyw to start.'

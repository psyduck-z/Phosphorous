# Build Phosphorous.exe on Windows.
#   powershell -ExecutionPolicy Bypass -File build.ps1
# Output: dist\Phosphorous\Phosphorous.exe  (+ dist\Phosphorous-windows.zip)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements-dev.txt

.\.venv\Scripts\python tools\make_icon.py
.\.venv\Scripts\python -m pytest -q tests
.\.venv\Scripts\python tools\evaluate.py
if ($LASTEXITCODE -ne 0) { throw "Detector accuracy is below 100% - not building." }

.\.venv\Scripts\pyinstaller --noconfirm Phosphorous.spec
Compress-Archive -Force -Path dist\Phosphorous -DestinationPath dist\Phosphorous-windows.zip
Write-Host "Built dist\Phosphorous\Phosphorous.exe"

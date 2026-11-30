# Build Phosphorus.exe on Windows.
#   powershell -ExecutionPolicy Bypass -File build.ps1
# Output: dist\Phosphorus\Phosphorus.exe  (+ dist\Phosphorus-windows.zip)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements-dev.txt

.\.venv\Scripts\python tools\make_icon.py
.\.venv\Scripts\python -m pytest -q tests
.\.venv\Scripts\python tools\evaluate.py
if ($LASTEXITCODE -ne 0) { throw "Detector accuracy is below 100% - not building." }

.\.venv\Scripts\pyinstaller --noconfirm Phosphorus.spec
Compress-Archive -Force -Path dist\Phosphorus -DestinationPath dist\Phosphorus-windows.zip
Write-Host "Built dist\Phosphorus\Phosphorus.exe"

$iscc = Get-ChildItem "${env:ProgramFiles(x86)}\Inno Setup*\ISCC.exe", "$env:ProgramFiles\Inno Setup*\ISCC.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($iscc) {
  $ver = .\.venv\Scripts\python -c "import phosphorus; print(phosphorus.__version__)"
  & $iscc.FullName /Qp "/DAppVer=$ver" installer\Phosphorus.iss
  Write-Host "Built dist\Phosphorus-Setup.exe"
} else {
  Write-Host "Inno Setup 6 not found - skipped the installer (winget install JRSoftware.InnoSetup)"
}

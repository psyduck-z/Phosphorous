# Proves the self-updater's file swap on real Windows: installs a "new version"
# zip over a copy of the app, then checks the new files are in place, no
# leftovers remain, and the updated app was started again.
#   pwsh tools/ci_update_test.ps1 -Dist dist\Phosphorous
param([Parameter(Mandatory)][string]$Dist)
$ErrorActionPreference = "Stop"
$Dist = (Resolve-Path $Dist).Path
$work = Join-Path $env:RUNNER_TEMP "phos-update-test"
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
$app = Join-Path $work "installed\Phosphorous"
$newRoot = Join-Path $work "new\Phosphorous"
New-Item -ItemType Directory (Split-Path $app) , (Split-Path $newRoot) | Out-Null
Copy-Item $Dist $app -Recurse
Copy-Item $Dist $newRoot -Recurse
Set-Content (Join-Path $newRoot "_internal\update-marker.txt") "new version"
$zip = Join-Path $work "Phosphorous-windows.zip"
Compress-Archive -Path $newRoot -DestinationPath $zip

# a stand-in for the running app that the helper must wait for
$old = Start-Process pwsh -ArgumentList "-NoProfile", "-Command", "Start-Sleep 4" -PassThru
$log = Join-Path $work "update.log"
python -c "from pathlib import Path; from phosphorous import updater; updater.apply(Path(r'$zip'), Path(r'$app'), $($old.Id), Path(r'$log'))"
if ($LASTEXITCODE -ne 0) { throw "apply() failed" }

$exe = Join-Path $app "Phosphorous.exe"
for ($t = 0; $t -lt 60; $t++) {
  $running = Get-Process Phosphorous -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
  if ($running -and (Test-Path (Join-Path $app "_internal\update-marker.txt"))) { break }
  Start-Sleep 1
}
Get-Content $log -ErrorAction SilentlyContinue
if (-not (Test-Path (Join-Path $app "_internal\update-marker.txt"))) { throw "new files were not installed" }
if (Get-ChildItem $app -Filter *.old) { throw ".old leftovers remain" }
if (-not $running) { throw "updated app was not restarted" }
$running | Stop-Process -Force
Write-Host "Self-update swap OK"

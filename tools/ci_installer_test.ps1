# Installer test on a real Windows machine: upgrade from the old "Phosphorous"
# (0.5.3, the real release), install, run, second launch, upgrade over a running
# copy, --quit, uninstall over a running copy.
#   pwsh tools/ci_installer_test.ps1 -Setup dist\Phosphorus-Setup.exe -OldSetup Phosphorous-Setup.exe
param([Parameter(Mandatory)][string]$Setup, [string]$OldSetup)
$ErrorActionPreference = "Stop"
$Setup = (Resolve-Path $Setup).Path
$dir = "$env:LOCALAPPDATA\Programs\Phosphorus"
$exe = "$dir\Phosphorus.exe"
$log = "$env:APPDATA\Phosphorus\phosphorus.log"
$lnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Phosphorus.lnk"
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$uninstKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{9FFB98C1-DAF4-4E24-BCC5-F76DBFB38C46}_is1"

function Count($pattern) {
  if (-not (Test-Path $log)) { return 0 }
  @(Select-String -Path $log -Pattern $pattern -ErrorAction SilentlyContinue).Count
}
function Fail($msg) { Get-Content $log -Tail 30 -ErrorAction SilentlyContinue; throw $msg }
function Start-App {
  $before = Count "ready \(hotkey"
  $p = Start-Process $exe -PassThru
  for ($i = 0; $i -lt 60; $i++) {
    if ((Count "ready \(hotkey") -gt $before) { return $p }
    if ($p.HasExited) { Fail "app exited early ($($p.ExitCode))" }
    Start-Sleep 1
  }
  Fail "app never became ready"
}
function Install {
  $p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=$env:RUNNER_TEMP\setup.log" -Wait -PassThru
  if ($p.ExitCode -ne 0) { Get-Content "$env:RUNNER_TEMP\setup.log" -Tail 40; throw "setup failed ($($p.ExitCode))" }
}

Get-Process Phosphorus -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2

# 0) upgrade from the old name: the real 0.5.3 "Phosphorous", installed and running,
#    with your settings and start-with-Windows on
if ($OldSetup) {
  $OldSetup = (Resolve-Path $OldSetup).Path
  Remove-Item "$env:APPDATA\Phosphorus" -Recurse -Force -ErrorAction SilentlyContinue  # left by earlier steps
  $oldDir = "$env:LOCALAPPDATA\Programs\Phosphorous"
  $oldData = "$env:APPDATA\Phosphorous"
  $oldLnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Phosphorous.lnk"
  $p = Start-Process $OldSetup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait -PassThru
  if ($p.ExitCode -ne 0) { throw "old setup failed ($($p.ExitCode))" }
  New-Item -ItemType Directory "$env:RUNNER_TEMP\my-shots" -Force | Out-Null
  New-Item -ItemType Directory $oldData -Force | Out-Null
  @{ save_folder = "$env:RUNNER_TEMP\my-shots"; hotkey = "alt x2"; version = 6 } | ConvertTo-Json |
    Set-Content "$oldData\config.json"
  $old = Start-Process "$oldDir\Phosphorous.exe" -PassThru
  for ($i = 0; $i -lt 60 -and -not ((Get-ItemProperty $runKey).Phosphorous); $i++) { Start-Sleep 1 }
  if (-not (Get-ItemProperty $runKey).Phosphorous) { throw "old app never registered start-with-Windows" }
  Start-Sleep 3
  Write-Host "Old Phosphorous 0.5.3 installed and running"

  Install
  if (-not $old.WaitForExit(10000)) { throw "installer did not close the old Phosphorous" }
  if (Test-Path $oldDir) { Get-ChildItem $oldDir -Recurse | Select-Object -First 10 | Format-Table FullName; throw "old folder left behind" }
  if (Test-Path $oldLnk) { throw "old Start menu shortcut left behind" }
  if (-not (Test-Path $lnk)) { throw "no Phosphorus Start menu shortcut" }
  $k = Get-ItemProperty $uninstKey
  if ($k.DisplayName -notlike "Phosphorus*" -or $k.InstallLocation.TrimEnd("\") -ne $dir) {
    throw "Apps entry not moved over: $($k.DisplayName) at $($k.InstallLocation)" }
  $run = Get-ItemProperty $runKey
  if ($run.Phosphorous) { throw "old Run entry left behind" }
  if ($run.Phosphorus -ne "`"$exe`"") { throw "start-with-Windows not moved over: $($run.Phosphorus)" }
  $app = Start-App
  $cfg = Get-Content "$env:APPDATA\Phosphorus\config.json" | ConvertFrom-Json
  if ($cfg.save_folder -ne "$env:RUNNER_TEMP\my-shots" -or $cfg.hotkey -ne "alt x2") {
    throw "settings not moved over: $($cfg.save_folder) / $($cfg.hotkey)" }
  if (Test-Path $oldData) { Write-Host "(old settings folder still there: $((Get-ChildItem $oldData).Name -join ', '))" }
  Stop-Process -Id $app.Id -Force; Start-Sleep 2
  # the rest of the test: default settings with a save folder (no Settings window at start)
  @{ save_folder = "$env:RUNNER_TEMP\my-shots"; version = 6 } | ConvertTo-Json |
    Set-Content "$env:APPDATA\Phosphorus\config.json"
  Write-Host "Upgrade from the old name (folder, shortcut, Apps entry, autostart, settings) OK"
}

# 1) fresh install
Install
if (-not (Test-Path $exe)) { throw "exe not installed at $exe" }
if (-not (Test-Path $lnk)) { throw "no Start menu shortcut" }
$v = (Get-ItemProperty $uninstKey).DisplayVersion
Write-Host "Installed $v -> $dir"

# 2) runs, registers start-with-Windows at the installed path
$app = Start-App
$cmd = (Get-ItemProperty $runKey).Phosphorus
if ($cmd -ne "`"$exe`"") { Fail "Run entry wrong: $cmd" }

# 3) launching it again opens Settings in the running copy instead of a duplicate
$before = Count "Settings opened by a second launch"
$shown = Count "Settings window shown"
$dup = Start-Process $exe -PassThru
if (-not $dup.WaitForExit(20000)) { Fail "second instance kept running" }
Start-Sleep 3
if ((Count "Settings opened by a second launch") -le $before) { Fail "second launch didn't reach the running copy" }
if ((Count "Settings window shown") -le $shown) { Fail "Settings window failed to open" }
if ((Count "Handling .* failed") -gt 0) { Fail "an app event raised an error" }
Write-Host "Second launch -> Settings OK"

# 4) upgrade while it is running: the installer must close it and succeed
Install
if (-not $app.WaitForExit(5000)) { Fail "installer did not close the running app" }
if (-not (Test-Path $exe)) { throw "exe missing after upgrade" }
Write-Host "Upgrade over running copy OK"

# 4b) what the app's updater does for a Setup.exe update: silent install with
#     /launch=1 closes the running copy and starts the new one by itself
$app = Start-App
$before = Count "ready \(hotkey"
# (-Wait would also wait for the app the installer starts: wait for the installer only)
$p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/launch=1" -PassThru
if (-not $p.WaitForExit(120000)) { throw "silent setup didn't finish" }
if ($p.ExitCode -ne 0) { throw "silent setup failed ($($p.ExitCode))" }
if (-not $app.WaitForExit(5000)) { Fail "installer did not close the running app" }
for ($i = 0; $i -lt 60 -and (Count "ready \(hotkey") -le $before; $i++) { Start-Sleep 1 }
if ((Count "ready \(hotkey") -le $before) { Fail "app was not started again after /launch=1" }
Get-Process Phosphorus -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2
Write-Host "Silent install with /launch=1 restarts the app OK"

# 5) Phosphorus.exe --quit closes the running copy cleanly
$app = Start-App
$q = Start-Process $exe -ArgumentList "--quit" -Wait -PassThru
if ($q.ExitCode -ne 0) { Fail "--quit returned $($q.ExitCode)" }
if (-not $app.WaitForExit(10000)) { Fail "app still running after --quit" }
if ((Count "--quit: closed") -lt 1) { Fail "--quit didn't confirm" }
Write-Host "--quit OK"

# 6) uninstall while running: everything goes, settings stay
$app = Start-App
Start-Process "$dir\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait
for ($i = 0; $i -lt 60 -and (Test-Path $dir); $i++) { Start-Sleep 1 }  # the uninstaller re-launches itself from %TEMP%
if (Test-Path $dir) { Get-ChildItem $dir -Recurse | Select-Object -First 20 | Format-Table FullName; throw "install folder still there" }
if (-not $app.HasExited) { throw "uninstall left the app running" }
if (Test-Path $lnk) { throw "Start menu shortcut left behind" }
if ((Get-ItemProperty $runKey).PSObject.Properties.Name -contains "Phosphorus") { throw "Run entry left behind" }
if (Test-Path $uninstKey) { throw "uninstall entry left behind" }
if (-not (Test-Path "$env:APPDATA\Phosphorus\config.json")) { throw "user settings were deleted" }
Write-Host "Installer OK"

# Installer test on a real Windows machine: install, run, second launch,
# upgrade over a running copy, --quit, uninstall over a running copy.
#   pwsh tools/ci_installer_test.ps1 -Setup dist\Phosphorous-Setup.exe
param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = "Stop"
$Setup = (Resolve-Path $Setup).Path
$dir = "$env:LOCALAPPDATA\Programs\Phosphorous"
$exe = "$dir\Phosphorous.exe"
$log = "$env:APPDATA\Phosphorous\phosphorous.log"
$lnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Phosphorous.lnk"
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$uninstKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{9FFB98C1-DAF4-4E24-BCC5-F76DBFB38C46}_is1"

function Count($pattern) { @(Select-String -Path $log -Pattern $pattern -ErrorAction SilentlyContinue).Count }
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

Get-Process Phosphorous -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2

# 1) fresh install
Install
if (-not (Test-Path $exe)) { throw "exe not installed at $exe" }
if (-not (Test-Path $lnk)) { throw "no Start menu shortcut" }
$v = (Get-ItemProperty $uninstKey).DisplayVersion
Write-Host "Installed $v -> $dir"

# 2) runs, registers start-with-Windows at the installed path
$app = Start-App
$cmd = (Get-ItemProperty $runKey).Phosphorous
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
Get-Process Phosphorous -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2
Write-Host "Silent install with /launch=1 restarts the app OK"

# 5) Phosphorous.exe --quit closes the running copy cleanly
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
if ((Get-ItemProperty $runKey).PSObject.Properties.Name -contains "Phosphorous") { throw "Run entry left behind" }
if (Test-Path $uninstKey) { throw "uninstall entry left behind" }
if (-not (Test-Path "$env:APPDATA\Phosphorous\config.json")) { throw "user settings were deleted" }
Write-Host "Installer OK"

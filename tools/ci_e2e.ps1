# End-to-end test on a real Windows desktop: shows sample pages full-size,
# presses the real global hotkeys, and checks the right files are saved.
#   pwsh tools/ci_e2e.ps1 -Exe dist\Phosphorous\Phosphorous.exe
param([Parameter(Mandatory)][string]$Exe)
$ErrorActionPreference = "Stop"
$Exe = (Resolve-Path $Exe).Path
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $env:RUNNER_TEMP "phos-e2e"
$log = "$env:APPDATA\Phosphorous\phosphorous.log"
Remove-Item $out -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory $out | Out-Null

# point the app at our folder (other settings keep their defaults)
@{ save_folder = $out; version = 2 } | ConvertTo-Json | Set-Content "$env:APPDATA\Phosphorous\config.json"

Add-Type @"
using System; using System.Runtime.InteropServices;
public class Keys { [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra); }
"@
function Press-CtrlF([int]$n) {
  $vk = [byte](0x70 + $n - 1)
  [Keys]::keybd_event(0x11, 0, 0, [UIntPtr]::Zero); [Keys]::keybd_event($vk, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
  [Keys]::keybd_event($vk, 0, 2, [UIntPtr]::Zero); [Keys]::keybd_event(0x11, 0, 2, [UIntPtr]::Zero)
}

$viewerScript = Join-Path $env:RUNNER_TEMP "viewer.ps1"
@'
param($img)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$f = New-Object Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.StartPosition = 'Manual'; $f.TopMost = $true
$f.Location = New-Object Drawing.Point(0, 0)
$i = [Drawing.Image]::FromFile($img); $f.ClientSize = $i.Size
$p = New-Object Windows.Forms.PictureBox; $p.Image = $i; $p.Dock = 'Fill'; $f.Controls.Add($p)
[Windows.Forms.Application]::Run($f)
'@ | Set-Content $viewerScript
function Show-Page($name) {
  Start-Process pwsh -ArgumentList @("-NoProfile", "-File", $viewerScript, (Join-Path $root "tests\fixtures\pages\$name")) -PassThru
}
function Wait-File($name, $seconds) {
  for ($t = 0; $t -lt $seconds; $t++) {
    if (Test-Path (Join-Path $out $name)) { return $true }
    Start-Sleep 1
  }
  return $false
}

$app = Start-Process $Exe -PassThru
$viewer = $null
try {
  Start-Sleep 20  # first launch: OCR model load
  if ($app.HasExited) { throw "app exited ($($app.ExitCode))" }

  # --- Ctrl+F3: one-shot capture named after the question ---------------------
  $viewer = Show-Page "Q12.png"; Start-Sleep 3
  Press-CtrlF 3
  if (-not (Wait-File "Q12.png" 40)) { throw "Ctrl+F3 did not save Q12.png" }
  Write-Host "Ctrl+F3 -> Q12.png OK"
  Stop-Process -Id $viewer.Id -Force; $viewer = $null

  # --- Ctrl+F3 on a page WITHOUT the correct/incorrect tag ----------------------
  $viewer = Show-Page "Q9.png"; Start-Sleep 3
  Press-CtrlF 3
  if (-not (Wait-File "Q9.png" 40)) { throw "Ctrl+F3 did not save Q9.png (no tag)" }
  Write-Host "Ctrl+F3 (no tag) -> Q9.png OK"

  # --- Ctrl+F2: watching mode ignores untagged pages, captures tagged ones -------
  Press-CtrlF 2; Start-Sleep 8
  if (Test-Path (Join-Path $out "Q9 (2).png")) { throw "watching mode captured an untagged page" }
  Stop-Process -Id $viewer.Id -Force; $viewer = $null
  $viewer = Show-Page "Q19.png"
  if (-not (Wait-File "Q19.png" 60)) { throw "watching mode did not save Q19.png" }
  Write-Host "Ctrl+F2 watching -> Q19.png OK"
  Start-Sleep 5
  $files = (Get-ChildItem $out -Filter *.png).Name
  Write-Host "Saved: $($files -join ', ')"
  if (($files | Where-Object { $_ -like "Q19*" }).Count -ne 1) { throw "Q19 saved more than once" }

  # --- no duplicates: restart watching on the same page, then Ctrl+F3 on it -------
  Press-CtrlF 2; Start-Sleep 2; Press-CtrlF 2; Start-Sleep 12   # off, on again
  $q19 = Join-Path $out "Q19.png"
  $before = (Get-Item $q19).LastWriteTimeUtc
  Press-CtrlF 3
  for ($t = 0; $t -lt 40 -and (Get-Item $q19).LastWriteTimeUtc -eq $before; $t++) { Start-Sleep 1 }
  if ((Get-Item $q19).LastWriteTimeUtc -eq $before) { throw "Ctrl+F3 did not replace Q19.png" }
  Start-Sleep 3
  $files = (Get-ChildItem $out -Filter *.png).Name
  Write-Host "Saved: $($files -join ', ')"
  $dups = $files | Where-Object { $_ -like "* (*).png" }
  if ($dups) { throw "duplicates made: $($dups -join ', ')" }
  Write-Host "No duplicates (restart watching + Ctrl+F3 on a saved question) OK"
  Write-Host "E2E PASSED"
}
finally {
  if ($viewer) { Stop-Process -Id $viewer.Id -Force -ErrorAction SilentlyContinue }
  Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue
  Get-Content $log -Tail 25
}

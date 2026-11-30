# End-to-end test on a real Windows desktop: shows sample pages full-size,
# taps the real global shortcuts (Ctrl x3 = watch, Ctrl+Shift x3 = capture now),
# checks the right files are saved, then goes through a clickable review
# (Show Answer <-> Hide Answer) question by question and checks Answers.xlsx.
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
function Tap-Keys([byte[]]$vks, [int]$times = 3) {
  for ($n = 0; $n -lt $times; $n++) {
    foreach ($vk in $vks) { [Keys]::keybd_event($vk, 0, 0, [UIntPtr]::Zero) }
    Start-Sleep -Milliseconds 40
    foreach ($vk in $vks) { [Keys]::keybd_event($vk, 0, 2, [UIntPtr]::Zero) }
    Start-Sleep -Milliseconds 110
  }
}
function Toggle-Watching { Tap-Keys @(0x11) }          # Ctrl x3
function Capture-Now { Tap-Keys @(0x11, 0x10) }        # Ctrl+Shift x3

# A clickable review: the bottom-right button toggles Show Answer / Hide Answer.
# Like you, the test moves to the next question itself (by writing "$state.goto").
$reviewScript = Join-Path $env:RUNNER_TEMP "review.ps1"
@'
param($dir, $state)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$script:pages = @("R1", "R2", "R3")
$script:i = 0; $script:revealed = $false
$f = New-Object Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.StartPosition = 'Manual'; $f.TopMost = $true
$f.Location = New-Object Drawing.Point(0, 0)
$script:p = New-Object Windows.Forms.PictureBox; $script:p.Dock = 'Fill'; $f.Controls.Add($script:p)
function Show-Current {
  $name = $script:pages[$script:i] + $(if ($script:revealed) { "a" } else { "" })
  $script:p.Image = [Drawing.Image]::FromFile((Join-Path $dir "$name.png"))
  $f.ClientSize = $script:p.Image.Size
  Set-Content $state $name
}
$script:p.Add_MouseClick({ param($s, $e)
  Add-Content "$state.log" "click $($e.X),$($e.Y) on $($script:pages[$script:i]) revealed=$($script:revealed)"
  if ($e.X -ge 845 -and $e.X -le 940 -and $e.Y -ge 577 -and $e.Y -le 620) {  # the bottom-right button
    $script:revealed = -not $script:revealed
    Show-Current
  }
})
$t = New-Object Windows.Forms.Timer; $t.Interval = 300
$t.Add_Tick({
  $g = Get-Content "$state.goto" -ErrorAction SilentlyContinue
  if ($g -and [int]$g -ne $script:i) { $script:i = [int]$g; $script:revealed = $false; Show-Current }
})
$t.Start()
Show-Current
[Windows.Forms.Application]::Run($f)
'@ | Set-Content $reviewScript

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
function Wait-Window($proc) {
  # the viewer is a fresh pwsh + WinForms: on a busy runner it can take a while to appear
  for ($t = 0; $t -lt 60; $t++) {
    $proc.Refresh()
    if ($proc.MainWindowHandle -ne 0) { Start-Sleep 1; return $proc }
    Start-Sleep -Milliseconds 500
  }
  throw "viewer window never appeared"
}
function Show-Page($name) {
  $proc = Start-Process pwsh -ArgumentList @("-NoProfile", "-File", $viewerScript, (Join-Path $root "tests\fixtures\pages\$name")) -PassThru
  Wait-Window $proc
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

  # --- Ctrl+Shift x3: one-shot capture named after the question ---------------------
  $viewer = Show-Page "Q12.png"; Start-Sleep 3
  Capture-Now
  if (-not (Wait-File "Q12.png" 40)) { throw "Ctrl+Shift x3 did not save Q12.png" }
  Write-Host "Ctrl+Shift x3 -> Q12.png OK"
  Stop-Process -Id $viewer.Id -Force; $viewer = $null

  # --- capture now on a page WITHOUT the correct/incorrect tag ----------------------
  $viewer = Show-Page "Q9.png"; Start-Sleep 3
  Capture-Now
  if (-not (Wait-File "Q9.png" 40)) { throw "Ctrl+Shift x3 did not save Q9.png (no tag)" }
  Write-Host "Ctrl+Shift x3 (no tag) -> Q9.png OK"

  # --- Ctrl x3: watching mode ignores untagged pages, captures tagged ones -------
  Toggle-Watching; Start-Sleep 8
  if (Test-Path (Join-Path $out "Q9 (2).png")) { throw "watching mode captured an untagged page" }
  Stop-Process -Id $viewer.Id -Force; $viewer = $null
  $viewer = Show-Page "Q19.png"
  if (-not (Wait-File "Q19.png" 60)) { throw "watching mode did not save Q19.png" }
  Write-Host "Ctrl x3 watching -> Q19.png OK"
  Start-Sleep 5
  $files = (Get-ChildItem $out -Filter *.png).Name
  Write-Host "Saved: $($files -join ', ')"
  if (($files | Where-Object { $_ -like "Q19*" }).Count -ne 1) { throw "Q19 saved more than once" }

  # --- no duplicates: restart watching on the same page, then capture now on it -------
  Toggle-Watching; Start-Sleep 2; Toggle-Watching; Start-Sleep 12   # off, on again
  $q19 = Join-Path $out "Q19.png"
  $before = (Get-Item $q19).LastWriteTimeUtc
  Capture-Now
  for ($t = 0; $t -lt 40 -and (Get-Item $q19).LastWriteTimeUtc -eq $before; $t++) { Start-Sleep 1 }
  if ((Get-Item $q19).LastWriteTimeUtc -eq $before) { throw "capture now did not replace Q19.png" }
  Start-Sleep 3
  $files = (Get-ChildItem $out -Filter *.png).Name
  Write-Host "Saved: $($files -join ', ')"
  $dups = $files | Where-Object { $_ -like "* (*).png" }
  if ($dups) { throw "duplicates made: $($dups -join ', ')" }
  Write-Host "No duplicates (restart watching + capture now on a saved question) OK"

  # --- answers: screenshot, Show Answer, read the right option, Hide Answer ------
  Toggle-Watching; Start-Sleep 3                        # stop
  Stop-Process -Id $viewer.Id -Force; $viewer = $null
  $state = Join-Path $env:RUNNER_TEMP "review-state.txt"
  Set-Content "$state.goto" "0"
  $viewer = Start-Process pwsh -ArgumentList @("-NoProfile", "-File", $reviewScript,
    (Join-Path $root "tests\fixtures\review"), $state) -PassThru
  $viewer = Wait-Window $viewer
  Toggle-Watching                                       # start
  $n = 0
  foreach ($q in 24, 31, 35) {
    if ($n -gt 0) { Set-Content "$state.goto" "$n" }    # you go to the next question
    $done = $false
    for ($t = 0; $t -lt 60 -and -not $done; $t++) {
      Start-Sleep 1
      $done = (Select-String -Path $log -Pattern "autopilot: Q$q " -Quiet)
    }
    if (-not $done) {
      if (Test-Path "$state.log") { Get-Content "$state.log" }
      throw "Q$q was not handled (screen: $(Get-Content $state -ErrorAction SilentlyContinue))"
    }
    Start-Sleep 2
    $shown = Get-Content $state
    if ($shown -like "*a") { throw "Q$q left with the answer showing (Hide Answer not clicked)" }
    $n++
  }
  Get-Content "$state.log"
  $clicks = (Get-Content "$state.log").Count
  if ($clicks -ne 4) { throw "expected 4 clicks (Show + Hide on 2 wrong answers), got $clicks" }
  $files = (Get-ChildItem $out -Filter *.png).Name
  Write-Host "Saved: $($files -join ', ')"
  foreach ($q in "Q24.png", "Q31.png", "Q35.png") { if ($files -notcontains $q) { throw "missing $q" } }
  python -c @"
import openpyxl, sys
ws = openpyxl.load_workbook(sys.argv[1]).active
rows = {ws.cell(r, 1).value: tuple(ws.cell(r, c).value for c in (2, 3, 4)) for r in range(2, ws.max_row + 1)}
want = {24: ('Incorrect', 'B', 'D'), 31: ('Incorrect', 'A', 'C'), 35: ('Correct', 'D', 'D'), 19: ('Correct', 'B', 'B')}
for q, w in want.items():
    print(q, ascii(rows.get(q)), 'OK' if rows.get(q) == w else 'WANT %s' % ascii(w))
assert all(rows.get(q) == w for q, w in want.items())
assert list(range(1, 41)) == [q for q in rows if isinstance(q, int)][:40]
"@ (Join-Path $out "Answers.xlsx")
  if ($LASTEXITCODE -ne 0) { throw "Answers.xlsx is wrong" }
  Write-Host "Answers (Show Answer -> read -> Hide Answer -> Answers.xlsx) OK"
  Write-Host "E2E PASSED"
}
finally {
  if ($viewer) { Stop-Process -Id $viewer.Id -Force -ErrorAction SilentlyContinue }
  Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue
  Get-Content $log -Tail 25
}

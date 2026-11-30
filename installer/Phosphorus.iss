; Phosphorus installer (Inno Setup 6). Built by CI:
;   ISCC.exe /DAppVer=0.3.0 installer\Phosphorus.iss   ->  dist\Phosphorus-Setup.exe
;
; Per-user, no admin: installs to %LOCALAPPDATA%\Programs\Phosphorus, adds a
; Start menu entry and an uninstaller (Settings > Apps). The app keeps updating
; itself in place from there. Settings in %APPDATA%\Phosphorus are left alone.
;
; Before 0.6.0 the app was called "Phosphorous" (misspelt). Installing over it
; closes it, removes its folder and shortcuts, and keeps its Settings > Apps
; entry (same AppId) and its start-with-Windows choice. The app itself moves
; %APPDATA%\Phosphorous over when it first starts.

#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
; Same id as UNINSTALL_KEY in phosphorus/winutil.py - never change it.
AppId={{9FFB98C1-DAF4-4E24-BCC5-F76DBFB38C46}
AppName=Phosphorus
AppVersion={#AppVer}
AppVerName=Phosphorus {#AppVer}
AppPublisher=psyduck-z
AppPublisherURL=https://github.com/psyduck-z/Phosphorous
AppSupportURL=https://github.com/psyduck-z/Phosphorous/issues
AppUpdatesURL=https://github.com/psyduck-z/Phosphorous/releases
DefaultDirName={autopf}\Phosphorus
; not the old "Phosphorous" folder an earlier version was installed in
UsePreviousAppDir=no
; fixed folder: the uninstaller can safely remove all of it
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Phosphorus-Setup
SetupIconFile=..\phosphorus\assets\logo.ico
UninstallDisplayIcon={app}\Phosphorus.exe
UninstallDisplayName=Phosphorus
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
WizardSizePercent=100
CloseApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[InstallDelete]
; clean upgrade: drop the previous version's runtime first
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\*.old"
; the app under its old name
Type: filesandordirs; Name: "{autopf}\Phosphorous"
Type: files; Name: "{autoprograms}\Phosphorous.lnk"
Type: files; Name: "{autodesktop}\Phosphorous.lnk"

[Files]
Source: "..\dist\Phosphorus\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Phosphorus"; Filename: "{app}\Phosphorus.exe"; Comment: "Saves CBT review screenshots named by question"
Name: "{autodesktop}\Phosphorus"; Filename: "{app}\Phosphorus.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Phosphorus.exe"; Description: "Start Phosphorus now"; Flags: nowait postinstall skipifsilent
; silent install by the app's own updater (/launch=1): start it again afterwards
Filename: "{app}\Phosphorus.exe"; Flags: nowait; Check: LaunchAfterSilent

[UninstallDelete]
; files the self-updater swapped in aren't in the install log
Type: filesandordirs; Name: "{app}"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  ApprovedKey = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run';

procedure StopPhosphorus();
var
  Code: Integer;
  Exe: String;
begin
  { ask nicely first, then make sure (any copy, e.g. an old unzipped one) }
  Exe := ExpandConstant('{app}\Phosphorus.exe');
  if FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Phosphorus.exe', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  { the app under its old name }
  Exe := ExpandConstant('{autopf}\Phosphorous\Phosphorous.exe');
  if FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Phosphorous.exe', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  Sleep(700);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Cmd: String;
  Approved: AnsiString;
begin
  if CurStep = ssPostInstall then
  begin
    { "start with Windows" under the old name: keep the choice, point it here }
    if RegQueryStringValue(HKCU, RunKey, 'Phosphorous', Cmd) then
    begin
      RegWriteStringValue(HKCU, RunKey, 'Phosphorus', '"' + ExpandConstant('{app}\Phosphorus.exe') + '"');
      RegDeleteValue(HKCU, RunKey, 'Phosphorous');
    end;
    if RegQueryBinaryValue(HKCU, ApprovedKey, 'Phosphorous', Approved) then
    begin
      RegWriteBinaryValue(HKCU, ApprovedKey, 'Phosphorus', Approved);
      RegDeleteValue(HKCU, ApprovedKey, 'Phosphorous');
    end;
  end;
end;

function LaunchAfterSilent(): Boolean;
begin
  Result := WizardSilent() and (ExpandConstant('{param:launch|0}') = '1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopPhosphorus();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopPhosphorus();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cmd: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { remove "start with Windows" only if it points at this copy }
    if RegQueryStringValue(HKCU, RunKey, 'Phosphorus', Cmd) and
       (Pos(Lowercase(ExpandConstant('{app}')), Lowercase(Cmd)) > 0) then
    begin
      RegDeleteValue(HKCU, RunKey, 'Phosphorus');
      RegDeleteValue(HKCU, ApprovedKey, 'Phosphorus');
    end;
  end;
end;

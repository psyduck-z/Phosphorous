; Phosphorous installer (Inno Setup 6). Built by CI:
;   ISCC.exe /DAppVer=0.3.0 installer\Phosphorous.iss   ->  dist\Phosphorous-Setup.exe
;
; Per-user, no admin: installs to %LOCALAPPDATA%\Programs\Phosphorous, adds a
; Start menu entry and an uninstaller (Settings > Apps). The app keeps updating
; itself in place from there. Settings in %APPDATA%\Phosphorous are left alone.

#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
; Same id as UNINSTALL_KEY in phosphorous/winutil.py - never change it.
AppId={{9FFB98C1-DAF4-4E24-BCC5-F76DBFB38C46}
AppName=Phosphorous
AppVersion={#AppVer}
AppVerName=Phosphorous {#AppVer}
AppPublisher=psyduck-z
AppPublisherURL=https://github.com/psyduck-z/Phosphorous
AppSupportURL=https://github.com/psyduck-z/Phosphorous/issues
AppUpdatesURL=https://github.com/psyduck-z/Phosphorous/releases
DefaultDirName={autopf}\Phosphorous
; fixed folder: the uninstaller can safely remove all of it
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Phosphorous-Setup
SetupIconFile=..\phosphorous\assets\logo.ico
UninstallDisplayIcon={app}\Phosphorous.exe
UninstallDisplayName=Phosphorous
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

[Files]
Source: "..\dist\Phosphorous\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Phosphorous"; Filename: "{app}\Phosphorous.exe"; Comment: "Saves CBT review screenshots named by question"
Name: "{autodesktop}\Phosphorous"; Filename: "{app}\Phosphorous.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Phosphorous.exe"; Description: "Start Phosphorous now"; Flags: nowait postinstall skipifsilent
; silent install by the app's own updater (/launch=1): start it again afterwards
Filename: "{app}\Phosphorous.exe"; Flags: nowait; Check: LaunchAfterSilent

[UninstallDelete]
; files the self-updater swapped in aren't in the install log
Type: filesandordirs; Name: "{app}"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  ApprovedKey = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run';

procedure StopPhosphorous();
var
  Code: Integer;
  Exe: String;
begin
  { ask nicely first, then make sure (any copy, e.g. an old unzipped one) }
  Exe := ExpandConstant('{app}\Phosphorous.exe');
  if FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Phosphorous.exe', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  Sleep(700);
end;

function LaunchAfterSilent(): Boolean;
begin
  Result := WizardSilent() and (ExpandConstant('{param:launch|0}') = '1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopPhosphorous();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopPhosphorous();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cmd: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { remove "start with Windows" only if it points at this copy }
    if RegQueryStringValue(HKCU, RunKey, 'Phosphorous', Cmd) and
       (Pos(Lowercase(ExpandConstant('{app}')), Lowercase(Cmd)) > 0) then
    begin
      RegDeleteValue(HKCU, RunKey, 'Phosphorous');
      RegDeleteValue(HKCU, ApprovedKey, 'Phosphorous');
    end;
  end;
end;

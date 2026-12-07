; Inno Setup script for MusicIntake. Built by build.ps1, which passes /DAppVersion.
; Since 0.6.0 the app is the desktop shell (MusicIntake.exe) with the Python engine in engine\.
; The AppId is unchanged, so this installer upgrades 0.5.0 and earlier in place.
#ifndef PackageDir
  #define PackageDir "package"
#endif
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
; Test builds override these so they can be installed next to the real app.
#ifndef AppName
  #define AppName "MusicIntake"
#endif
#ifndef AppGuid
  #define AppGuid "6E0B7A52-3C4D-4B8E-9C1A-5D2F7E8A9B10"
#endif

[Setup]
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Bilgin Ozkan
AppPublisherURL=https://github.com/mversion/musicintake
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; Installs for the current user without an admin prompt; the dialog lets
; you choose "all users" (Program Files) instead.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=installer
OutputBaseFilename=MusicIntake-Setup-{#AppVersion}
SetupIconFile=musicintake.ico
UninstallDisplayIcon={app}\MusicIntake.exe
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Upgrades replace the program files; settings in %APPDATA%\MusicIntake are never touched.
Source: "{#PackageDir}\MusicIntake\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Clear the previous version's program files so old ones don't linger:
; the classic app's libraries and ffmpeg (up to 0.5.0) and the engine (0.6.0 on).
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\ffmpeg"
Type: filesandordirs; Name: "{app}\engine"

[Registry]
; The app adds this itself when "Start with Windows" is ticked; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "MusicIntake"; Flags: uninsdeletevalue dontcreatekey

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\MusicIntake.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\MusicIntake.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MusicIntake.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; The built-in updater runs this installer silently with /UPDATE=1: start the new version again.
Filename: "{app}\MusicIntake.exe"; Parameters: "--updated"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

// The desktop app (0.6.0 on) closes itself, engine included, when started with --quit.
// The classic app (0.5.0 and earlier) has no engine folder; Windows' Restart Manager
// (CloseApplications) asks it to close instead.
procedure QuitRunningApp;
var
  ResultCode: Integer;
begin
  if FileExists(ExpandConstant('{app}\engine\musicintake-engine.exe')) then
  begin
    Exec(ExpandConstant('{app}\MusicIntake.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(2000);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // The app quits right after starting the update; give it a moment to let go of its files.
  if IsUpdate then
    Sleep(3000);
  QuitRunningApp;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    QuitRunningApp;
end;

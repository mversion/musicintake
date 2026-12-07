; Inno Setup script for MusicIntake. Built by build.ps1, which passes /DAppVersion.
#ifndef PackageDir
  #define PackageDir "package"
#endif
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E0B7A52-3C4D-4B8E-9C1A-5D2F7E8A9B10}
AppName=MusicIntake
AppVersion={#AppVersion}
AppVerName=MusicIntake {#AppVersion}
AppPublisher=Bilgin Ozkan
DefaultDirName={autopf}\MusicIntake
DefaultGroupName=MusicIntake
DisableProgramGroupPage=yes
; Installs for the current user without an admin prompt; the dialog lets
; you choose "all users" (Program Files) instead.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=installer
OutputBaseFilename=MusicIntake-Setup-{#AppVersion}
SetupIconFile=musicintake.ico
UninstallDisplayIcon={app}\MusicIntake.exe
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
; Clear the previous version's bundled libraries so old files don't linger.
Type: filesandordirs; Name: "{app}\_internal"

[Registry]
; The app adds this itself when "Start with Windows" is ticked; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "MusicIntake"; Flags: uninsdeletevalue dontcreatekey

[Icons]
Name: "{autoprograms}\MusicIntake"; Filename: "{app}\MusicIntake.exe"
Name: "{autodesktop}\MusicIntake"; Filename: "{app}\MusicIntake.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MusicIntake.exe"; Description: "{cm:LaunchProgram,MusicIntake}"; Flags: nowait postinstall skipifsilent
; The built-in updater runs this installer silently with /UPDATE=1: start the new version again.
Filename: "{app}\MusicIntake.exe"; Parameters: "--updated"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // The app quits right after starting the update; give it a moment to let go of its files.
  if IsUpdate then
    Sleep(3000);
  Result := '';
end;

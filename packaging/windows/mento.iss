; Windows installer of mento (Inno Setup 6), from the PyInstaller folder dist\mento.
;   iscc /DAppVersion=3.6.0 packaging\windows\mento.iss
; Per-user install, no admin rights: the programs in %LOCALAPPDATA%\Programs\Mento,
; added to the user's PATH (mento in a terminal), a Start Menu entry and the panel
; icon at login — the same shortcuts as `mento install`.

#ifndef AppVersion
  #error Pass the version: iscc /DAppVersion=X.Y.Z
#endif

[Setup]
AppId={{6F0C2B57-4C1E-4E39-9C3B-2D7A3B1E6A10}
AppName=Mento
AppVersion={#AppVersion}
AppPublisher=Otomata
AppPublisherURL=https://mento.cc
AppSupportURL=https://github.com/otomata-tech/mento
DefaultDirName={localappdata}\Programs\Mento
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes
OutputDir=..\..\dist
OutputBaseFilename=Mento-{#AppVersion}-windows-x64-setup
Compression=lzma2/max
SolidCompression=yes
SetupIconFile=..\..\src\mento\icons\mento.ico
UninstallDisplayIcon={app}\mento-tray.exe
UninstallDisplayName=Mento
CloseApplications=force

[Files]
Source: "..\..\dist\mento\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\Mento"; Filename: "{app}\mento-tray.exe"; Comment: "Record meetings: panel icon to start, pause and stop"
Name: "{userstartup}\Mento"; Filename: "{app}\mento-tray.exe"

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Check: NotInPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\mento-tray.exe"; Description: "Start the panel icon"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM mento-tray.exe /F"; Flags: runhidden; RunOnceId: "StopTray"

[Code]
function UserPath(): string;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Result) then
    Result := '';
end;

function NotInPath(Dir: string): Boolean;
begin
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(UserPath()) + ';') = 0;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Path: string;
  Dir: string;
  P: Integer;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  Path := UserPath();
  Dir := ExpandConstant('{app}');
  P := Pos(';' + Uppercase(Dir), Uppercase(Path));
  if P > 0 then
  begin
    Delete(Path, P, Length(Dir) + 1);
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', Path);
  end;
end;

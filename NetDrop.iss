#ifndef AppVersion
  #define AppVersion "2.10.1"
#endif

[Setup]
AppId={{7E8B6C91-4A3F-4D2B-9E55-8F1C4C10A9D2}
AppName=NetDrop
AppVersion={#AppVersion}
AppVerName=NetDrop v{#AppVersion}
AppPublisher=Emmanuel-le-geek
AppPublisherURL=https://github.com/Emmanuel-le-geek/NetDrop
AppSupportURL=https://github.com/Emmanuel-le-geek/NetDrop/issues
AppUpdatesURL=https://github.com/Emmanuel-le-geek/NetDrop/releases
DefaultDirName={localappdata}\Programs\NetDrop
DefaultGroupName=NetDrop
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
OutputDir=dist
OutputBaseFilename=NetDrop_Setup
SetupIconFile=assets\netdrop.ico
UninstallDisplayIcon={app}\NetDrop.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "Lancer NetDrop automatiquement au démarrage de Windows (réduit près de l'horloge)"; GroupDescription: "Démarrage"; Flags: unchecked

[Files]
Source: "dist\NetDrop\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "browser-extension\*"; DestDir: "{app}\browser-extension"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\NetDrop"; Filename: "{app}\NetDrop.exe"
Name: "{autodesktop}\NetDrop"; Filename: "{app}\NetDrop.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "NetDrop"; ValueData: """{app}\NetDrop.exe"" --minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\NetDrop.exe"; Description: "{cm:LaunchProgram,NetDrop}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\NetDrop.exe"; Parameters: "{code:GetSilentLaunchParams}"; Flags: nowait postinstall; Check: ShouldAutoLaunchSilent

[Code]
function HasCmdParam(const ParamName: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), ParamName) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function ShouldAutoLaunchSilent(): Boolean;
begin
  Result := WizardSilent and HasCmdParam('/AUTOSTART');
end;

function GetSilentLaunchParams(Param: String): String;
begin
  if HasCmdParam('/MINIMIZED') then
    Result := '--minimized'
  else
    Result := '';
end;

procedure CloseRunningNetDrop();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM NetDrop.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(600);
end;

function InitializeSetup(): Boolean;
begin
  CloseRunningNetDrop();
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  CloseRunningNetDrop();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExistingVal: String;
  NewVal: String;
begin
  if CurStep = ssPostInstall then
  begin
    // Met à jour le chemin du démarrage automatique si l'utilisateur l'avait déjà activé
    if RegQueryStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'NetDrop', ExistingVal) then
    begin
      NewVal := '"' + ExpandConstant('{app}\NetDrop.exe') + '" --minimized';
      if CompareText(ExistingVal, NewVal) <> 0 then
        RegWriteStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'NetDrop', NewVal);
    end;
  end;
end;

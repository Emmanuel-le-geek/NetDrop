#ifndef AppVersion
  #define AppVersion "2.11.25"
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
Name: "firewall"; Description: "Autoriser NetDrop dans le pare-feu Windows (recommandé pour les transferts P2P et téléchargements directs)"; GroupDescription: "Réseau";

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

procedure ConfigureWindowsFirewall();
var
  ExePath: String;
  PsCmd: String;
  ResultCode: Integer;
begin
  ExePath := ExpandConstant('{app}\NetDrop.exe');
  StringChangeEx(ExePath, '''', '''''', True);
  PsCmd :=
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (Sortant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (TCP Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (TCP Sortant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (UDP Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop P2P (UDP Sortant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop Découverte (UDP 47892 Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop Découverte (UDP 47892 Sortant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop LAN (TCP 47891 Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall delete rule name=''NetDrop LAN (UDP 47890 Entrant)'' | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop P2P (TCP Entrant)'' dir=in action=allow protocol=TCP program=''' + ExePath + ''' enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop P2P (TCP Sortant)'' dir=out action=allow protocol=TCP program=''' + ExePath + ''' enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop P2P (UDP Entrant)'' dir=in action=allow protocol=UDP program=''' + ExePath + ''' enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop P2P (UDP Sortant)'' dir=out action=allow protocol=UDP program=''' + ExePath + ''' enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop Découverte (UDP 47892 Entrant)'' dir=in action=allow protocol=UDP localport=47892 enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop Découverte (UDP 47892 Sortant)'' dir=out action=allow protocol=UDP localport=47892 enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop LAN (TCP 47891 Entrant)'' dir=in action=allow protocol=TCP localport=47891 enable=yes profile=domain,private,public | Out-Null; ' +
    'netsh advfirewall firewall add rule name=''NetDrop LAN (UDP 47890 Entrant)'' dir=in action=allow protocol=UDP localport=47890 enable=yes profile=domain,private,public | Out-Null; ' +
    '$aria = Join-Path (Split-Path ''' + ExePath + ''') ''aria2c.exe''; ' +
    'if (Test-Path $aria) { ' +
      'netsh advfirewall firewall delete rule name=''NetDrop Aria2 (Entrant)'' | Out-Null; ' +
      'netsh advfirewall firewall delete rule name=''NetDrop Aria2 (Sortant)'' | Out-Null; ' +
      'netsh advfirewall firewall add rule name=''NetDrop Aria2 (Entrant)'' dir=in action=allow program=$aria enable=yes profile=domain,private,public | Out-Null; ' +
      'netsh advfirewall firewall add rule name=''NetDrop Aria2 (Sortant)'' dir=out action=allow program=$aria enable=yes profile=domain,private,public | Out-Null ' +
    '}"';

  if IsAdminInstallMode or IsAdmin then
    Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
  else if not WizardSilent then
    ShellExec('runas', ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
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
    if WizardIsTaskSelected('firewall') then
      ConfigureWindowsFirewall();
  end;
end;

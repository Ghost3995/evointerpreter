#include "common.iss"

[Setup]
AppId={{{#MyAppGuid}}
AppName={#MyAppName} (Quick Update)
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright={#MyAppCopyright}
DefaultDirName={code:GetExistingInstallDir}
UsePreviousAppDir=no
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=EvoInterpreter-QuickUpdate-v{#MyAppVersion}
SetupIconFile=app_icon.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
CreateUninstallRegKey=no
Uninstallable=no
CloseApplications=force
CloseApplicationsFilter=EvoInterpreter.exe,TeamsAudioCapture.exe
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal\app\__pycache__"

[Files]
Source: "..\app\*"; DestDir: "{app}\_internal\app"; Excludes: "__pycache__,*\__pycache__,*.pyc,*.pyo"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "runtime_abi_v1.txt"; DestDir: "{app}\_internal"; Flags: ignoreversion
Source: "MeetingPerfLog.cmd"; DestDir: "{app}"; Flags: ignoreversion

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
// 這個小更新檔只更新已經裝好的 4.x。3.x 要用完整安裝檔升級（EvoInterpreter-Setup-v*.exe）
const
  UninstallSubKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#MyAppGuid}}_is1';

function ReadInstalledDirFromRoot(RootKey: Integer): String;
var
  DirVal: String;
begin
  Result := '';
  if RegQueryStringValue(RootKey, UninstallSubKey, 'InstallLocation', DirVal) and (DirVal <> '') then
    Result := RemoveBackslashUnlessRoot(DirVal)
  else if RegQueryStringValue(RootKey, UninstallSubKey, 'Inno Setup: App Path', DirVal) and (DirVal <> '') then
    Result := RemoveBackslashUnlessRoot(DirVal);
end;

function IsCompatibleInstallDir(const Dir: String): Boolean;
begin
  Result := (Dir <> '') and FileExists(Dir + '\{#MyAppExeName}') and FileExists(Dir + '\_internal\runtime_abi_v1.txt');
end;

function GetExistingInstallDir(Param: String): String;
begin
  Result := ReadInstalledDirFromRoot(HKCU);
  if IsCompatibleInstallDir(Result) then
    Exit;
  Result := ExpandConstant('{localappdata}\Programs\EvoInterpreter');
  if IsCompatibleInstallDir(Result) then
    Exit;
  Result := ExpandConstant('{commonpf}\EvoInterpreter');
  if IsCompatibleInstallDir(Result) then
    Exit;
  Result := ReadInstalledDirFromRoot(HKLM);
  if IsCompatibleInstallDir(Result) then
    Exit;
  Result := ExpandConstant('{localappdata}\Programs\EvoInterpreter');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  TargetDir: String;
begin
  Result := '';
  TargetDir := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  if not IsCompatibleInstallDir(TargetDir) then
  begin
    Result := '找不到已經安裝的譯活 4.x（' + TargetDir + '）。請先用完整安裝檔 EvoInterpreter-Setup-v*.exe 安裝。' + #13#10 +
      'EvoInterpreter 4.x was not found. Please run the full installer (EvoInterpreter-Setup-v*.exe) first.';
    Exit;
  end;
  CloseRunning(TargetDir);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  TargetDir: String;
  IsCommonInstall: Boolean;
begin
  if CurStep = ssPostInstall then
  begin
    TargetDir := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
    IsCommonInstall := False;
    if RegKeyExists(HKCU, UninstallSubKey) and SameText(ReadInstalledDirFromRoot(HKCU), TargetDir) then
      RegWriteStringValue(HKCU, UninstallSubKey, 'DisplayVersion', '{#MyAppVersion}');
    if RegKeyExists(HKLM, UninstallSubKey) and SameText(ReadInstalledDirFromRoot(HKLM), TargetDir) then
    begin
      RegWriteStringValue(HKLM, UninstallSubKey, 'DisplayVersion', '{#MyAppVersion}');
      IsCommonInstall := True;
    end;
    RepairShortcuts(TargetDir, IsCommonInstall, True);
    AllDone := True;
    if IsAppUpdate() then
      StartApp(TargetDir + '\{#MyAppExeName}');
  end;
end;

procedure DeinitializeSetup();
begin
  if IsAppUpdate() and RunningClosed and not AllDone then
    StartApp(ExpandConstant('{app}\{#MyAppExeName}'));
end;

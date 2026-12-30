; 完整安裝檔（setup.iss）和更新檔（setup_patch.iss）共用：名稱、關掉開著的程式、裝完或失敗後重開。
#define MyAppName "譯活 EvoInterpreter"
#define MyAppVersion "4.0.10"
#define MyAppPublisher "EvoInterpreter"
#define MyAppCopyright "Copyright (C) 2026 Ghost3995"
#define MyAppURL "https://github.com/Ghost3995/evointerpreter"
#define MyAppExeName "EvoInterpreter.exe"
#define MyAppUserModelId "EvoInterpreter.Desktop.App"
; AppId：4.0 起是新的（跟 3.x 各自一筆），之後永遠不改
#define MyAppGuid "2C7A5E19-6B0D-4F3C-9E58-41D7A0B3C8F6"

[Files]
Source: "close_ei.ps1"; Flags: dontcopy
Source: "repair_shortcuts.ps1"; Flags: dontcopy
Source: "check_start.ps1"; Flags: dontcopy

[Code]
var
  RunningClosed, AllDone: Boolean;

// App 裡按「更新」時帶 /UPDATEFROM=<目前版本>：裝完由安裝程式把新版開起來，沒裝成就把原本的開回來
function IsAppUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATEFROM|}') <> '';
end;

procedure StartApp(const Exe: String);
var
  ResultCode: Integer;
begin
  Log('Starting ' + Exe);
  if not Exec(Exe, '', ExtractFileDir(Exe), SW_SHOWNORMAL, ewNoWait, ResultCode) then
    Log('Could not start it: ' + SysErrorMessage(ResultCode));
end;

// 只關安裝目錄裡的程式（別的資料夾裡的不動）。v3.71 (#82)：先留「是安裝程式關的」紙條再關，下次啟動不會誤報閃退；腳本跑不了就直接關
procedure CloseRunning(const TargetDir: String);
var
  ResultCode: Integer;
  PsCmd: String;
begin
  PsCmd := '-NoProfile -NonInteractive -Command "Get-Process EvoInterpreter,TeamsLiveTranslator,TeamsAudioCapture -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith(' + #39 + TargetDir + '\' + #39 + ', [System.StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force"';
  try
    ExtractTemporaryFile('close_ei.ps1');
    if not Exec('powershell.exe', '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\close_ei.ps1') + '" -TargetDir "' + TargetDir + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      ResultCode := -1;
  except
    ResultCode := -1;
  end;
  if ResultCode <> 0 then
    Exec('powershell.exe', PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  RunningClosed := True;
  Sleep(350);
end;

// 工作列釘選、桌面捷徑改成指向這一版（3.x 的也一起改）。做不到不影響安裝
procedure RepairShortcuts(const TargetDir: String; IsCommonInstall, CreateStartMenu: Boolean);
var
  Params: String;
  ResultCode: Integer;
begin
  if Pos('/NOICONS', UpperCase(GetCmdTail)) > 0 then
    Exit;
  try
    ExtractTemporaryFile('repair_shortcuts.ps1');
    Params := '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + ExpandConstant('{tmp}\repair_shortcuts.ps1') +
      '" -AppDir "' + TargetDir + '" -AppName "{#MyAppName}" -ExeName "{#MyAppExeName}" -AppUserModelId "{#MyAppUserModelId}"';
    if CreateStartMenu then
      Params := Params + ' -CreateStartMenu';
    if IsCommonInstall then
      Params := Params + ' -IsCommonScope';
    Exec('powershell.exe', Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Log('Shortcut repair exit code: ' + IntToStr(ResultCode));
  except
    Log('Shortcut repair skipped: ' + GetExceptionMessage);
  end;
end;

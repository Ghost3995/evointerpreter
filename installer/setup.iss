#include "common.iss"

[Setup]
AppId={{{#MyAppGuid}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright={#MyAppCopyright}
AppPublisherURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\EvoInterpreter
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=EvoInterpreter-Setup-v{#MyAppVersion}
SetupIconFile=app_icon.ico
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=force
CloseApplicationsFilter=EvoInterpreter.exe,TeamsAudioCapture.exe
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal\app\__pycache__"

[Files]
Source: "..\dist\EvoInterpreter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "MeetingPerfLog.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\LICENSE-EXCEPTION.md"; DestDir: "{app}"; Flags: ignoreversion

; 更新前先放到旁邊的上一版（見 [Code] 的「從 4.x 更新」）；平常裝完就清掉，這裡是防萬一
[UninstallDelete]
Type: filesandordirs; Name: "{app}\_previous"
Type: filesandordirs; Name: "{app}\_remove_*"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; AppUserModelID: "{#MyAppUserModelId}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; AppUserModelID: "{#MyAppUserModelId}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent; Check: UpgradeOk

[Code]
// ---- 從 3.x（Teams Live Translator）升級 ----
// 4.0 裝在自己的資料夾，3.x 一個檔案都不動，直到新版裝好、而且真的開得起來（--install-check）。
// 之後才：把 3.x 帶著的 NVIDIA 檔案搬到加速包資料夾（不用重新下載 594 MB）→ 釘選與捷徑改指向 4.0 → 移除 3.x。
// 前面任何一步沒過：移除剛裝的 4.0、把 3.x 開回來。設定、模型、逐字稿所在的資料夾從頭到尾不動。
const
  OldUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F5E3B4A-4C91-4E2F-9A67-7C9D1B3E2F10}_is1';
  OldExeName = 'TeamsLiveTranslator.exe';
  // ---- 從 4.x 更新（#125）----
  // 同一個資料夾：動手之前把上一版整個移到 _previous（同一顆磁碟改名，不是複製），新版裝在空出來的位置，開得起來才刪掉上一版。
  // 開不起來、裝到一半失敗或按了取消：把上一版（連同解除安裝的登錄資料、捷徑）放回去。
  // 裝到一半斷電：_previous 裡的 restore.txt 還在，下次執行安裝檔時先放回去再重來。
  BackupName = '_previous';
  BackupMarker = 'restore.txt';
  NewUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#MyAppGuid}}_is1';
var
  BackupDir: String;  // 上一版現在放在哪（空的＝沒有）
  OldDir, NewUninstaller: String;
  OldIsCommon, HadNew, CheckFailed: Boolean;

function DirFromKey(RootKey: Integer): String;
begin
  Result := '';
  if not RegQueryStringValue(RootKey, OldUninstallKey, 'InstallLocation', Result) or (Result = '') then
    RegQueryStringValue(RootKey, OldUninstallKey, 'Inno Setup: App Path', Result);
  Result := RemoveBackslashUnlessRoot(Result);
  if (Result <> '') and not FileExists(Result + '\' + OldExeName) then
    Result := '';
end;

procedure FindOldVersion();
begin
  OldIsCommon := False;
  OldDir := DirFromKey(HKCU);
  if OldDir = '' then
  begin
    OldDir := DirFromKey(HKLM);
    OldIsCommon := OldDir <> '';
  end;
  if OldDir <> '' then
    Log('Found the 3.x version in ' + OldDir);
end;

// 跟 app\config.py 的 pick_user_data_dir 同一套規則
function UserDataDir(): String;
var
  Base: String;
begin
  Base := GetEnv('LOCALAPPDATA');
  if Base = '' then
    Base := ExpandConstant('{localappdata}');
  Result := Base + '\EvoInterpreter';
  if FileExists(Result + '\config.json') then
    Exit;
  if FileExists(Base + '\TeamsLiveTranslator\config.json') or DirExists(Base + '\TeamsLiveTranslator\offline_models') then
    Result := Base + '\TeamsLiveTranslator';
end;

procedure MoveCudaFile(const Name, Sha256: String);
var
  Src, Dest: String;
begin
  Src := OldDir + '\_internal\' + Name;
  Dest := UserDataDir() + '\offline_models\cuda12\' + Name;
  if FileExists(Dest) or not FileExists(Src) then
    Exit;
  try
    if CompareText(GetSHA256OfFile(Src), Sha256) <> 0 then
    begin
      Log(Name + ': different version, not kept');
      Exit;
    end;
    ForceDirectories(ExtractFileDir(Dest));
    if RenameFile(Src, Dest) then
      Log(Name + ': moved')
    else if CopyFile(Src, Dest + '.part', False) and RenameFile(Dest + '.part', Dest) then
      Log(Name + ': copied')
    else
    begin
      DeleteFile(Dest + '.part');
      Log(Name + ': could not be kept');
    end;
  except
    Log(Name + ': ' + GetExceptionMessage);
  end;
end;

procedure RemoveOldVersion();
var
  ResultCode, I: Integer;
  Uninstaller: String;
begin
  Uninstaller := OldDir + '\unins000.exe';
  if OldIsCommon or not FileExists(Uninstaller) then
  begin
    Log('The 3.x version is left in place (installed for all users, or no uninstaller)');
    Exit;
  end;
  if not Exec(Uninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;
  for I := 1 to 120 do
  begin
    if not FileExists(Uninstaller) then
      break;
    Sleep(500);
  end;
  Log('3.x uninstaller exit code ' + IntToStr(ResultCode) + ', removed: ' + IntToStr(Ord(not FileExists(Uninstaller))));
  // 小更新檔後來才加進去的檔案，3.x 的移除程式不認得。只清我們自己的 _internal；資料夾裡有別的東西就留著
  if not FileExists(Uninstaller) and not FileExists(OldDir + '\' + OldExeName) then
  begin
    DelTree(OldDir + '\_internal', True, True, True);
    DeleteFile(OldDir + '\MeetingPerfLog.cmd');
    RemoveDir(OldDir);
  end;
end;

// 安裝檔放在安裝資料夾最上層的東西；其他檔案不是我們的，不碰
function OwnItem(I: Integer): String;
begin
  case I of
    0: Result := '_internal';
    1: Result := '{#MyAppExeName}';
    2: Result := 'MeetingPerfLog.cmd';
    3: Result := 'LICENSE.txt';
    4: Result := 'LICENSE-EXCEPTION.md';
    5: Result := 'unins000.exe';
    6: Result := 'unins000.dat';
    7: Result := 'unins000.msg';
  else
    Result := '';
  end;
end;

function LinkFile(I: Integer): String;
begin
  case I of
    0: Result := ExpandConstant('{autoprograms}\{#MyAppName}\{#MyAppName}.lnk');
    1: Result := ExpandConstant('{autoprograms}\{#MyAppName}\Uninstall {#MyAppName}.lnk');
    2: Result := ExpandConstant('{autodesktop}\{#MyAppName}.lnk');
  else
    Result := '';
  end;
end;

function PathExists(const Path: String): Boolean;
begin
  Result := FileExists(Path) or DirExists(Path);
end;

// 防毒軟體掃描時會暫時鎖住檔案：最多等 15 秒
function MoveItem(const Src, Dest: String): Boolean;
var
  I: Integer;
begin
  Result := RenameFile(Src, Dest);
  for I := 1 to 30 do
  begin
    if Result then
      Exit;
    Sleep(500);
    Result := RenameFile(Src, Dest);
  end;
  Log('Could not move ' + Src);
end;

function RunReg(const Params: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\reg.exe'), Params + ' /reg:64', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function UninstallKeyPath(): String;
begin
  if IsAdminInstallMode then
    Result := '"HKLM\' + NewUninstallKey + '"'
  else
    Result := '"HKCU\' + NewUninstallKey + '"';
end;

procedure DeleteLeftovers(const Dir: String);
var
  Rec: TFindRec;
begin
  if FindFirst(Dir + '\_remove_*', Rec) then
  try
    repeat
      DelTree(Dir + '\' + Rec.Name, True, True, True);
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

// 把上一版放回去。做到一半停掉的話 restore.txt 還在，再做一次就好
function RestorePrevious(const Dir: String): Boolean;
var
  I: Integer;
  Backup, Trash: String;
begin
  Result := True;
  Backup := Dir + '\' + BackupName;
  Trash := Dir + '\_remove_' + GetDateTimeString('yyyymmddhhnnss', #0, #0);
  ForceDirectories(Trash);
  for I := 0 to 7 do
    if PathExists(Backup + '\' + OwnItem(I)) then
    begin
      if PathExists(Dir + '\' + OwnItem(I)) and not MoveItem(Dir + '\' + OwnItem(I), Trash + '\' + OwnItem(I)) then
        Result := False
      else if not MoveItem(Backup + '\' + OwnItem(I), Dir + '\' + OwnItem(I)) then
        Result := False;
    end;
  if Result then
  begin
    if FileExists(Backup + '\uninstall.reg') then
    begin
      RunReg('delete ' + UninstallKeyPath() + ' /f');
      if not RunReg('import "' + Backup + '\uninstall.reg"') then
        Log('The uninstall entry could not be put back');
    end;
    for I := 0 to 2 do
      if FileExists(Backup + '\link' + IntToStr(I)) and not FileExists(LinkFile(I)) then
      begin
        ForceDirectories(ExtractFileDir(LinkFile(I)));
        CopyFile(Backup + '\link' + IntToStr(I), LinkFile(I), False);
      end;
    DeleteFile(Backup + '\' + BackupMarker);
    DelTree(Backup, True, True, True);
  end;
  DeleteLeftovers(Dir);
  Log('Previous version put back: ' + IntToStr(Ord(Result)));
end;

// 程式本體有沒有完整放回去（只差說明檔沒關係）；沒有的話不要打開，不然只會跳錯誤視窗
function PreviousUsable(const Dir: String): Boolean;
begin
  Result := FileExists(Dir + '\{#MyAppExeName}') and DirExists(Dir + '\_internal')
    and not PathExists(Dir + '\' + BackupName + '\{#MyAppExeName}') and not PathExists(Dir + '\' + BackupName + '\_internal');
end;

function SetPreviousAside(const Dir: String): Boolean;
var
  I: Integer;
  Backup: String;
begin
  Result := False;
  Backup := Dir + '\' + BackupName;
  DelTree(Backup, True, True, True);  // 沒有 restore.txt 的＝上次裝好了、只是沒刪乾淨
  if DirExists(Backup) or not ForceDirectories(Backup) then
    Exit;
  if RunReg('export ' + UninstallKeyPath() + ' "' + Backup + '\uninstall.tmp" /y') then
    RenameFile(Backup + '\uninstall.tmp', Backup + '\uninstall.reg');
  for I := 0 to 2 do
    if FileExists(LinkFile(I)) then
      CopyFile(LinkFile(I), Backup + '\link' + IntToStr(I), False);
  if not SaveStringToFile(Backup + '\' + BackupMarker, 'The previous version is kept here while an update is installed.', False) then
    Exit;
  Result := True;
  for I := 0 to 7 do
    if Result and PathExists(Dir + '\' + OwnItem(I)) then
      Result := MoveItem(Dir + '\' + OwnItem(I), Backup + '\' + OwnItem(I));
  if Result then
    Log('Previous version set aside')
  else
    RestorePrevious(Dir);
end;

procedure DropPrevious();
begin
  if BackupDir = '' then
    Exit;
  DeleteFile(BackupDir + '\' + BackupName + '\' + BackupMarker);
  if not DelTree(BackupDir + '\' + BackupName, True, True, True) then
    Log('Part of the previous version could not be deleted; the next update deletes it');
  BackupDir := '';
end;

// 上一版重新打開後會說一次「更新沒有成功」（app\diagnostics.py 的 take_failed_update）
procedure LeaveNote();
begin
  ForceDirectories(UserDataDir() + '\logs');
  SaveStringToFile(UserDataDir() + '\logs\update_failed.txt', '{#MyAppVersion}', False);
end;

// Python 換版本時檔名會變：打包時就擋下來，不要讓好的新版被當成壞的
#ifnexist "..\dist\EvoInterpreter\_internal\python311.dll"
  #error NewVersionStarts checks python311.dll, but the build does not contain it
#endif
#ifnexist "..\dist\EvoInterpreter\_internal\vcruntime140.dll"
  #error NewVersionStarts checks vcruntime140.dll, but the build does not contain it
#endif
#ifnexist "..\dist\EvoInterpreter\_internal\base_library.zip"
  #error NewVersionStarts checks base_library.zip, but the build does not contain it
#endif
function NewVersionStarts(): Boolean;
var
  ResultCode: Integer;
begin
  WizardForm.StatusLabel.Caption := 'Checking that the new version starts...';
  // 檔案不完整時，新版會停在錯誤視窗（還沒跑到我們的程式），所以由外面限時（check_start.ps1，#126）
  try
    ExtractTemporaryFile('check_start.ps1');
    if not Exec('powershell.exe', '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\check_start.ps1') +
      '" -Exe "' + ExpandConstant('{app}\{#MyAppExeName}') + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      ResultCode := -1;
  except
    ResultCode := -1;
  end;
  Log('check_start exit code: ' + IntToStr(ResultCode));
  // 直接問的時候沒有人在外面限時：少了這幾個檔案，程式會停在錯誤視窗等人按，所以先看檔案在不在（#131）
  // 192 = 指令檔問不了（例如 PowerShell 受限模式），不代表新版壞了：直接問（#127）。程式真的不見時，直接問也會沒過
  if (ResultCode >= 100) and (ResultCode <> 192) then
    ResultCode := ResultCode - 100
  else if not (FileExists(ExpandConstant('{app}\_internal\python311.dll')) and FileExists(ExpandConstant('{app}\_internal\vcruntime140.dll')) and
    FileExists(ExpandConstant('{app}\_internal\base_library.zip'))) then
    ResultCode := -1
  else if not Exec(ExpandConstant('{app}\{#MyAppExeName}'), '--install-check', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;  // 靠 launcher.py 自己的時間上限
  Log('--install-check exit code: ' + IntToStr(ResultCode));
  Result := ResultCode = 0;
end;

procedure UpgradeFromOldVersion();
begin
  WizardForm.StatusLabel.Caption := 'Moving over from Teams Live Translator...';
  MoveCudaFile('cudnn_cnn64_9.dll', '556639d57c09ec3e988281a9804e8339052c82868b37d290add25994d2ade66f');
  MoveCudaFile('cudnn_ops64_9.dll', '489e72dfa697c425c947768585e15bfb78700dd09cf4db1714be0ea2146f08d1');
  MoveCudaFile('cublas64_12.dll', '52ce5ba0ec5327d39be6021f0f9362d2ed4d64d7206f9b5afc06398d827b8e82');
  MoveCudaFile('cublasLt64_12.dll', '71705a7cf0923f4ab034d0d2620bbfc989ff669ac3d79f868b7a7c597ca559c5');
  // 先改釘選再移除：3.x 的移除程式會把還指著它自己的釘選拿掉
  RepairShortcuts(ExpandConstant('{app}'), False, False);
  RemoveOldVersion();
end;

function UpgradeOk(): Boolean;
begin
  Result := not CheckFailed;
end;

function FilesInUse(): String;
begin
  Result := 'Some files of {#MyAppName} are in use, so nothing was changed. Please restart Windows and try again.' + #13#10 +
    '有檔案正被其他程式使用，這次沒有更新。請重新開機後再試一次。';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  TargetDir: String;
begin
  Result := '';
  if (BackupDir <> '') and RestorePrevious(BackupDir) then  // 按了「上一步」再來一次
    BackupDir := '';
  TargetDir := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  FindOldVersion();
  if CompareText(OldDir, TargetDir) = 0 then
  begin
    if OldDir <> '' then
      Result := 'Please choose a different folder: the 3.x version is installed in ' + OldDir + '.';
    Exit;
  end;
  CloseRunning(TargetDir);
  if OldDir <> '' then
    CloseRunning(OldDir);
  DeleteLeftovers(TargetDir);
  if FileExists(TargetDir + '\' + BackupName + '\' + BackupMarker) then
  begin
    Log('The last update was interrupted');
    if not RestorePrevious(TargetDir) then
      Result := FilesInUse();
  end;
  HadNew := FileExists(TargetDir + '\{#MyAppExeName}');
  if HadNew and (Result = '') then
  begin
    if SetPreviousAside(TargetDir) then
      BackupDir := TargetDir
    else
      Result := FilesInUse();
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then
    Exit;
  NewUninstaller := ExpandConstant('{uninstallexe}');
  // 全新安裝沒有上一版可以退，不用檢查
  if (OldDir <> '') or (BackupDir <> '') then
    CheckFailed := not NewVersionStarts();
  if CheckFailed then
    Exit;
  DropPrevious();
  if OldDir <> '' then
    UpgradeFromOldVersion();
  AllDone := True;
  if IsAppUpdate() then
    StartApp(ExpandConstant('{app}\{#MyAppExeName}'));
end;

function GetCustomSetupExitCode(): Integer;
begin
  Result := 0;
  if CheckFailed then
    Result := 20;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and CheckFailed then
    WizardForm.FinishedLabel.Caption := '{#MyAppName} {#MyAppVersion} could not start on this PC. Click Finish to go back to the version you had.' + #13#10 +
      '新版在這台電腦上開不起來，按 Finish 會退回原本的版本。';
end;

procedure DeinitializeSetup();
var
  ResultCode: Integer;
  AppDir: String;
begin
  if AllDone or not RunningClosed then
    Exit;
  AppDir := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  if HadNew and (IsAppUpdate() or CheckFailed) then
    LeaveNote();
  if BackupDir <> '' then
  begin
    if not RestorePrevious(BackupDir) then
      SuppressibleMsgBox('The previous version could not be put back because files are in use. Please restart Windows and run this installer again. Your settings and transcripts are safe.' + #13#10 +
        '有檔案正被使用，原本的版本放不回去。請重新開機，再執行一次這個安裝檔。設定和逐字稿都還在。', mbError, MB_OK, IDOK)
    else if CheckFailed then
      SuppressibleMsgBox('{#MyAppName} {#MyAppVersion} could not start on this PC, so the version you had was put back. Your settings are unchanged.' + #13#10 +
        '新版在這台電腦上開不起來，已經退回原本的版本。設定沒有更動。', mbError, MB_OK, IDOK);
  end
  else if CheckFailed then
  begin
    if (not HadNew) and FileExists(NewUninstaller) then
      Exec(NewUninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    SuppressibleMsgBox('{#MyAppName} {#MyAppVersion} could not start on this PC, so it was removed. Teams Live Translator is unchanged.' + #13#10 +
      '新版在這台電腦上開不起來，已經移除；原本的版本沒有更動。', mbError, MB_OK, IDOK);
  end;
  if IsAppUpdate() then
  begin
    // 從哪一版按「更新」的就開哪一版（3.x 也還在的電腦，以前會開成 3.x）
    if Pos('3.', ExpandConstant('{param:UPDATEFROM|}')) = 1 then
    begin
      if (OldDir <> '') and FileExists(OldDir + '\' + OldExeName) then
        StartApp(OldDir + '\' + OldExeName);
    end
    else if PreviousUsable(AppDir) then
      StartApp(AppDir + '\{#MyAppExeName}');
  end;
end;

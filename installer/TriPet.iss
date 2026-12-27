; Compile with scripts/release.py. Fixture builds never touch real shortcuts, Run, or user data.
#ifndef Payload
#error Payload is required
#endif
#define AppName "TriPet"
#ifdef Fixture
#define DataDir Fixture + "\profile\TriPet"
#define MenuDir Fixture + "\menu"
#define DeskDir Fixture + "\desktop"
#define RunKey "Software\TriPetFixture\" + FixtureId
#else
#define DataDir "{localappdata}\TriPet"
#define MenuDir "{userprograms}\TriPet"
#define DeskDir "{userdesktop}"
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#endif

[Setup]
#ifdef Fixture
AppId=TriPetFixture{#FixtureId}
CreateUninstallRegKey=no
DefaultDirName={#Fixture}\install
#else
AppId=TriPet.Desktop.x64
DefaultDirName={localappdata}\Programs\TriPet
#endif
AppName=TriPet
AppVersion={#AppVersion}
AppVerName=TriPet {#AppVersion}
UninstallDisplayName=TriPet
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutDir}
OutputBaseFilename=TriPet-Setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
DisableDirPage=no
DisableProgramGroupPage=yes
DirExistsWarning=no
CloseApplications=no
RestartApplications=no
SetupLogging=no
UsePreviousTasks=no
SetupMutex=TriPet.Install.{#MutexId}

[Messages]
SetupWindowTitle=安装 %1
ButtonNext=下一步(&N)
ButtonBack=上一步(&B)
ButtonInstall=安装(&I)
ButtonFinish=完成(&F)
ButtonCancel=取消
ButtonWizardBrowse=浏览…
WizardSelectDir=选择安装目录
SelectDirDesc=将 [name] 安装在哪里？
SelectDirLabel3=程序按版本单独保存。个人数据位于当前用户的本地应用数据目录。
SelectDirBrowseLabel=如需更改路径，请选择一个空的程序目录。
WizardSelectTasks=启动偏好
SelectTasksDesc=选择快捷方式与登录行为
SelectTasksLabel2=可在「设置 → 系统与诊断 → 启动与更新」中调整开机自启。
WizardReady=准备安装
ReadyLabel1=即将安装 [name]。请保存工作并退出运行中的桌宠。
ReadyLabel2a=安装将检查本地数据库并保留旧版程序。单击“安装”继续。
ReadyMemoDir=安装位置
ReadyMemoTasks=附加选项
WizardInstalling=正在安装
InstallingLabel=正在安装 [name] 并检查启动环境…
FinishedHeadingLabel=[name] 已安装
FinishedLabel=程序及恢复指南可从开始菜单打开。
ConfirmUninstall=确认卸载 %1 及其组件吗？
UninstalledAll=已卸载 %1。

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked
Name: "startup"; Description: "登录 Windows 时启动 TriPet"; Flags: unchecked

[Files]
Source: "{#Payload}\*"; DestDir: "{tmp}\payload"; Flags: recursesubdirs dontcopy
Source: "{#Payload}\*"; DestDir: "{code:NewDir}"; Flags: recursesubdirs createallsubdirs ignoreversion

Source: "{#FileList}"; DestDir: "{code:NewDir}"; Flags: ignoreversion

[INI]
Filename: "{app}\tripet-install.ini"; Section: "Owned"; Key: "build-{code:NewBuild}"; String: "{#ListHash}"; Flags: uninsdeleteentry uninsdeletesectionifempty
Filename: "{app}\tripet-install.ini"; Section: "Install"; Key: "Build"; String: "{code:NewBuild}"; Flags: uninsdeleteentry uninsdeletesectionifempty

[UninstallDelete]
Type: files; Name: "{app}\tripet-install.ini"

[Icons]
Name: "{#MenuDir}\TriPet"; Filename: "{code:NewDir}\TriPet.exe"; WorkingDir: "{code:NewDir}"
Name: "{#MenuDir}\TriPet 恢复指南"; Filename: "{code:NewDir}\Recovery.txt"
Name: "{#MenuDir}\TriPet 上一版目录"; Filename: "{code:OldDir}"; Check: HasPrevious
Name: "{#DeskDir}\TriPet"; Filename: "{code:NewDir}\TriPet.exe"; WorkingDir: "{code:NewDir}"; Check: ShouldCreateDesktopIcon

[Run]
Filename: "{code:NewDir}\TriPet.exe"; Description: "启动 TriPet"; Flags: nowait postinstall skipifsilent

[Code]
var
  Previous, Target: Integer;
  Purge, WasEnabled, WasDesktopIcon: Boolean;

function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: Boolean; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function GetExitCodeProcess(hProcess: THandle; var lpExitCode: DWORD): Boolean;
  external 'GetExitCodeProcess@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function Attr(Path: String): Cardinal;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function GetLongPathName(lpszShortPath: String; lpszLongPath: String; cchBuffer: DWORD): DWORD;
  external 'GetLongPathNameW@kernel32.dll stdcall';

function CanonPath(Path: String): String;
var
  Cur, Tail, Buf: String;
  Len: DWORD;
begin
  Result := RemoveBackslashUnlessRoot(Trim(Path));
  if Result = '' then Exit;
  Cur := Result;
  Tail := '';
  while (Cur <> '') and (not FileExists(Cur)) and (not DirExists(Cur)) do begin
    if Tail = '' then
      Tail := ExtractFileName(Cur)
    else
      Tail := ExtractFileName(Cur) + '\' + Tail;
    if ExtractFileDir(Cur) = Cur then Break;
    Cur := ExtractFileDir(Cur);
  end;
  if (Cur <> '') and (FileExists(Cur) or DirExists(Cur)) then begin
    SetLength(Buf, 1024);
    Len := GetLongPathName(Cur, Buf, Length(Buf));
    if (Len > 0) and (Len < Length(Buf)) then begin
      Cur := RemoveBackslashUnlessRoot(Copy(Buf, 1, Len));
      if Tail <> '' then
        Result := Cur + '\' + Tail
      else
        Result := Cur;
    end;
  end;
end;

function Profile: String;
begin
  Result := ExpandConstant('{#DataDir}');
end;

function StaleLock(LockPath: String): Boolean;
var
  Lines: TArrayOfString;
  Pid: Integer;
  Proc: THandle;
  Code: DWORD;
begin
  Result := False;
  if (not LoadStringsFromFile(LockPath, Lines)) or (GetArrayLength(Lines) = 0) then Exit;
  Pid := StrToIntDef(Trim(Lines[0]), 0);
  if Pid <= 0 then Exit;
  // PROCESS_QUERY_LIMITED_INFORMATION = $1000; STILL_ACTIVE = 259; ERROR_INVALID_PARAMETER = 87
  Proc := OpenProcess($1000, False, Pid);
  if Proc = 0 then begin
    Result := DLLGetLastError = 87;
    Exit;
  end;
  try
    if GetExitCodeProcess(Proc, Code) and (Code <> 259) then
      Result := True;
  finally
    CloseHandle(Proc);
  end;
end;

function LockActive: Boolean;
var
  LockPath: String;
begin
  LockPath := Profile + '\running.lock';
  if not FileExists(LockPath) then begin
    Result := False;
    Exit;
  end;
  if StaleLock(LockPath) then begin
    Log('Ignoring stale running.lock from exited process');
    Result := False;
    Exit;
  end;
  Result := True;
end;

function Idle: Boolean;
begin
  Result := not LockActive;
  while not Result do begin
    if SuppressibleMsgBox('检测到 TriPet 运行锁。请保存工作，从托盘退出桌宠，等待退出完成后重试。' + #13#10 +
        '若上次异常中断，请先手动启动并正常退出一次。', mbInformation,
        MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then Exit;
    Result := not LockActive;
  end;
end;

function VersionDir(N: Integer): String;
begin
  Result := ExpandConstant('{app}\versions\build-') + IntToStr(N);
end;

function OldDir(Param: String): String;
begin
  Result := VersionDir(Previous);
end;

function HasPrevious: Boolean;
begin
  Result := (Previous > 0) and FileExists(OldDir('') + '\TriPet.exe');
end;

function NewDir(Param: String): String;
begin
  Result := VersionDir(Target);
end;

function NewBuild(Param: String): String;
begin
  Result := IntToStr(Target);
end;

function RunCommand(Dir: String): String;
begin
  Result := '"' + Dir + '\TriPet.exe" --autostart';
end;

function GetCurrent: Integer;
begin
  Result := GetIniInt('Install', 'Build', 0, 0, 1000000, ExpandConstant('{app}\tripet-install.ini'));
end;

function OwnRun(Dir: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(HKCU, '{#RunKey}', 'TriPet', V) and
    (CompareText(V, RunCommand(Dir)) = 0);
end;

function OwnAnyRun: Boolean;
var
  V, Prefix, Suffix, Mid: String;
  I: Integer;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, '{#RunKey}', 'TriPet', V) then Exit;
  Prefix := '"' + ExpandConstant('{app}\versions\build-');
  Suffix := '\TriPet.exe" --autostart';
  if Length(V) <= Length(Prefix) + Length(Suffix) then Exit;
  if (CompareText(Copy(V, 1, Length(Prefix)), Prefix) <> 0) or
     (CompareText(Copy(V, Length(V) - Length(Suffix) + 1, Length(Suffix)), Suffix) <> 0) then Exit;
  Mid := Copy(V, Length(Prefix) + 1, Length(V) - Length(Prefix) - Length(Suffix));
  for I := 1 to Length(Mid) do
    if (Mid[I] < '0') or (Mid[I] > '9') then Exit;
  Result := True;
end;

function OwnDesktopShortcut: Boolean;
var
  LnkPath, TargetPath, Prefix, Suffix, Mid: String;
  ShellObj, ShortcutObj: Variant;
  I: Integer;
begin
  Result := False;
  LnkPath := ExpandConstant('{#DeskDir}\TriPet.lnk');
  if (not FileExists(LnkPath)) or ((Attr(LnkPath) and $400) <> 0) then Exit;
  try
    ShellObj := CreateOleObject('WScript.Shell');
    ShortcutObj := ShellObj.CreateShortcut(LnkPath);
    TargetPath := CanonPath(String(ShortcutObj.TargetPath));
  except
    Exit;
  end;
  Prefix := CanonPath(ExpandConstant('{app}')) + '\versions\build-';
  Suffix := '\TriPet.exe';
  if Length(TargetPath) <= Length(Prefix) + Length(Suffix) then Exit;
  if (CompareText(Copy(TargetPath, 1, Length(Prefix)), Prefix) <> 0) or
     (CompareText(Copy(TargetPath, Length(TargetPath) - Length(Suffix) + 1, Length(Suffix)), Suffix) <> 0) then Exit;
  Mid := Copy(TargetPath, Length(Prefix) + 1, Length(TargetPath) - Length(Prefix) - Length(Suffix));
  for I := 1 to Length(Mid) do
    if (Mid[I] < '0') or (Mid[I] > '9') then Exit;
  Result := True;
end;

function ShouldCreateDesktopIcon: Boolean;
begin
  Result := WizardIsTaskSelected('desktopicon') or WasDesktopIcon;
end;

function PlainTree(Dir: String): Boolean;
var
  F: TFindRec;
  Child: String;
begin
  Result := False;
  if (Attr(Dir) and $400) <> 0 then Exit;
  if FindFirst(AddBackslash(Dir) + '*', F) then
    try
      repeat
        if (F.Name <> '.') and (F.Name <> '..') then begin
          Child := AddBackslash(Dir) + F.Name;
          if (F.Attributes and $400) <> 0 then Exit;
          if (F.Attributes and $10) <> 0 then
            if not PlainTree(Child) then Exit;
        end;
      until not FindNext(F);
    finally
      FindClose(F);
    end;
  Result := True;
end;

// Enumerate the actual tree. Never construct a deletion path from manifest text.
// Preserve unknown/changed files and only remove directories that become empty.
procedure RemoveOwnedFiles(Dir, Prefix: String; Entries: TStringList);
var
  F: TFindRec;
  Full, Rel, Expected: String;
  Index: Integer;
begin
  if (Attr(Dir) and $400) <> 0 then Exit;
  if FindFirst(AddBackslash(Dir) + '*', F) then
    try
      repeat
        if (F.Name <> '.') and (F.Name <> '..') and ((F.Attributes and $400) = 0) then begin
          Full := AddBackslash(Dir) + F.Name;
          Rel := Prefix + F.Name;
          if (F.Attributes and $10) <> 0 then begin
            if Entries.IndexOf('D ' + Rel) >= 0 then begin
              RemoveOwnedFiles(Full, Rel + '\', Entries);
              RemoveDir(Full);
            end;
          end else begin
            Index := Entries.IndexOf('F ' + Rel);
            if Index >= 0 then begin
              Expected := Entries[Index + 1];
              if CompareText(GetSHA256OfFile(Full), Expected) = 0 then
                DeleteFile(Full);
            end;
          end;
        end;
      until not FindNext(F);
    finally
      FindClose(F);
    end;
end;

procedure PruneBuild(Num: Integer);
var
  Dir, ListFile, Ini, Key, Expected, Rel: String;
  Rows: TArrayOfString;
  I: Integer;
  Entries: TStringList;
begin
  Dir := VersionDir(Num);
  ListFile := Dir + '\tripet-files.sha256';
  Ini := ExpandConstant('{app}\tripet-install.ini');
  Key := 'build-' + IntToStr(Num);
  Expected := GetIniString('Owned', Key, '', Ini);
  if (Length(Expected) <> 64) or OwnRun(Dir) or not FileExists(ListFile) then Exit;
  if not PlainTree(Dir) then Exit;
  if CompareText(GetSHA256OfFile(ListFile), Expected) <> 0 then Exit;
  if not LoadStringsFromFile(ListFile, Rows) then Exit;
  Entries := TStringList.Create;
  try
    for I := 0 to GetArrayLength(Rows) - 1 do begin
      if (Length(Rows[I]) < 67) or (Copy(Rows[I], 65, 2) <> '  ') then Exit;
      Rel := Copy(Rows[I], 67, Length(Rows[I]));
      Entries.Add('F ' + Rel);
      Entries.Add(Copy(Rows[I], 1, 64));
      Rel := ExtractFileDir(Rel);
      while Rel <> '' do begin
        if Entries.IndexOf('D ' + Rel) >= 0 then Break;
        Entries.Add('D ' + Rel);
        Rel := ExtractFileDir(Rel);
      end;
    end;
    if Entries.IndexOf('F TriPet.exe') < 0 then Exit;
    RemoveOwnedFiles(Dir, '', Entries);
    DeleteFile(ListFile);
    RemoveDir(Dir);
    DeleteIniEntry('Owned', Key, Ini);
  finally
    Entries.Free;
  end;
end;

procedure PruneOldBuilds;
var
  F: TFindRec;
  Num: Integer;
begin
  if Previous <= 1 then Exit;
  if (Attr(ExpandConstant('{app}\versions')) and $400) <> 0 then Exit;
  if FindFirst(ExpandConstant('{app}\versions\build-*'), F) then
    try
      repeat
        Num := StrToIntDef(Copy(F.Name, 7, Length(F.Name)), 0);
        if (Num > 0) and (Num < Previous) and (F.Name = 'build-' + IntToStr(Num)) and
           ((F.Attributes and $410) = $10) then begin
          try
            PruneBuild(Num);
          except
            Log('Preserving inaccessible build: ' + F.Name);
          end;
        end;
      until not FindNext(F);
    finally
      FindClose(F);
    end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Dir, Probe: String;
  Status: Integer;
begin
  Result := '请先退出 TriPet。';
  if not Idle then Exit;
  Dir := ExpandConstant('{app}');
  Result := '请选择个人数据目录以外的独立安装目录。';
  if (Pos(Lowercase(AddBackslash(Profile)), Lowercase(AddBackslash(Dir))) = 1) or
    (Pos(Lowercase(AddBackslash(Dir)), Lowercase(AddBackslash(Profile))) = 1) then Exit;
  Result := '安装目录包含链接，请另选独立目录。';
  if DirExists(Dir) and ((Attr(Dir) and $400) <> 0) then Exit;
  if DirExists(Dir + '\versions') and ((Attr(Dir + '\versions') and $400) <> 0) then Exit;
  Previous := GetCurrent;
  Target := Previous + 1;
  while DirExists(NewDir('')) do Target := Target + 1;
  WasEnabled := HasPrevious and OwnRun(OldDir(''));
  WasDesktopIcon := HasPrevious and OwnDesktopShortcut;
  Result := '启动检查或备份失败。请退出旧版、检查磁盘空间和数据完整性。旧版与已有备份均保留。';
  Probe := ExpandConstant('{tmp}\payload');
  try
    ExtractTemporaryFiles('{tmp}\payload\*');
    if not Exec(Probe + '\TriPet.exe', '--prepare-install "' + Profile + '"', Probe,
        SW_HIDE, ewWaitUntilTerminated, Status) or (Status <> 0) then Exit;
  except
    Exit;
  end;
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin
    if WasEnabled or WizardIsTaskSelected('startup') then
      if not RegWriteStringValue(HKCU, '{#RunKey}', 'TriPet', RunCommand(NewDir(''))) then
        Log('Unable to set startup preference');
    PruneOldBuilds;
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := Idle;
  if not Result then Exit;
  Previous := GetCurrent;
  Purge := False;
#ifdef Fixture
  Purge := FileExists(ExpandConstant('{#Fixture}\confirm-purge'));
  if Purge then Log('Fixture cleanup selected');
#else
  if not UninstallSilent then
    if MsgBox('是否同时删除本机 TriPet 数据？' + #13#10 +
      '选择“否”保留设置、聊天、角色与备份。系统凭据需在 Windows 凭据管理器中单独移除。',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      Purge := MsgBox('确认永久删除 ' + Profile + ' 及全部本地备份？此操作不可撤销。',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
#endif
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Safe: Boolean;
begin
  if CurUninstallStep = usUninstall then begin
    if OwnAnyRun then
      RegDeleteValue(HKCU, '{#RunKey}', 'TriPet');
  end;
  if (CurUninstallStep = usPostUninstall) and Purge and DirExists(Profile) then begin
    Safe := not LockActive and PlainTree(Profile);
    if not Safe then Log('Cleanup skipped: linked folder or running lock');
    if Safe then Safe := DelTree(Profile, True, True, True);
    if not Safe then
      SuppressibleMsgBox('部分数据无法清除或目录包含链接。请手动核对 ' + Profile,
        mbInformation, MB_OK, IDOK);
  end;
  if CurUninstallStep = usPostUninstall then begin
    if DirExists(ExpandConstant('{app}\versions')) and ((Attr(ExpandConstant('{app}\versions')) and $400) = 0) then
      RemoveDir(ExpandConstant('{app}\versions'));
    if DirExists(ExpandConstant('{app}')) and ((Attr(ExpandConstant('{app}')) and $400) = 0) then
      RemoveDir(ExpandConstant('{app}'));
  end;
#ifdef Fixture
  // The initial uninstaller can exit before the temporary copy finishes.
  // Signal only after the real cleanup callbacks have run.
  if CurUninstallStep = usDone then begin
    if Purge then
      SaveStringToFile(ExpandConstant('{#Fixture}\purge.done'), 'done', False)
    else
      SaveStringToFile(ExpandConstant('{#Fixture}\keep.done'), 'done', False);
  end;
#endif
end;

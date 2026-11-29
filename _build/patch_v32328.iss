; 小莹AI v3.23.28 独立修复补丁：全站高帧率 · 启动与切页提速 · 帧率预算制
; 只覆盖改动文件，不动运行时资源、不动登录态、不动数据库。
; 内置版本闸门：机器上已装的版本比本补丁新时，补丁直接退出，绝不回写旧代码。
#define MyAppName "小莹智能工作台 修复补丁"
#define MyAppVersion "3.23.28"

[Setup]
AppId={{A7C2E914-6B3D-4F28-9C51-7D6E0A3B2C48}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={localappdata}\Programs\XiaoyingAI
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=D:\_xy_build\补丁
OutputBaseFilename=小莹AI-修复补丁-v3.23.28-启动与切页提速
SetupIconFile=D:\_xy_stage_cur\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=no
CreateUninstallRegKey=no
VersionInfoVersion=3.23.28.0
VersionInfoDescription=小莹AI v3.23.28 修复补丁（玻璃材质提速 5.7 倍）

[InstallDelete]
Type: files; Name: "{app}\xiaoying\mouse_swarm.py"

[Files]
Source: "D:\_xy_stage_cur\run.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\hang_watchdog.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\asset_boot.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\dash2.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\__init__.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\theme.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\glass.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\app.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\settings_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\selection_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\profit_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\traffic_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\direct_agent_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\pet.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\config.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\yingdao_exec.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\cursor_layer.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\ball_art.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\chat_float.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\frame_clock.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying\activity.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\xiaoying_browser_host.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage_cur\docs\browser_home.html"; DestDir: "{app}\docs"; Flags: ignoreversion

[Run]
Filename: "{app}\启动.bat"; Description: "补丁装好了，立即启动小莹"; Flags: postinstall nowait skipifsilent shellexec unchecked

[Code]
// 读出 app 目录下 xiaoying\__init__.py 里的 __version__，拿不到就返回空串
function InstalledVersion(): String;
var
  Lines: TArrayOfString;
  i: Integer;
  s: String;
begin
  Result := '';
  if not LoadStringsFromFile(ExpandConstant('{app}\xiaoying\__init__.py'), Lines) then
    exit;
  for i := 0 to GetArrayLength(Lines) - 1 do
  begin
    s := Lines[i];
    if Pos('__version__', s) > 0 then
    begin
      s := Copy(s, Pos('__version__', s) + 11, Length(s));
      if Pos('"', s) > 0 then
      begin
        s := Copy(s, Pos('"', s) + 1, Length(s));
        Result := Copy(s, 1, Pos('"', s) - 1);
      end
      else if Pos('''', s) > 0 then
      begin
        s := Copy(s, Pos('''', s) + 1, Length(s));
        Result := Copy(s, 1, Pos('''', s) - 1);
      end;
      exit;
    end;
  end;
end;

// 取版本号第 idx 段（从 0 开始），只认前三段
function VerPart(v: String; idx: Integer): Integer;
var
  i, p: Integer;
  s: String;
begin
  s := v;
  for i := 0 to idx - 1 do
  begin
    p := Pos('.', s);
    if p = 0 then begin Result := 0; exit; end;
    s := Copy(s, p + 1, Length(s));
  end;
  p := Pos('.', s);
  if p > 0 then s := Copy(s, 1, p - 1);
  Result := StrToIntDef(Trim(s), 0);
end;

function IsOlder(installed, patch: String): Boolean;
var
  i, x, y: Integer;
begin
  Result := False;
  if installed = '' then exit;
  for i := 0 to 2 do
  begin
    x := VerPart(installed, i);
    y := VerPart(patch, i);
    if x > y then begin Result := True; exit; end;
    if x < y then begin Result := False; exit; end;
  end;
end;

// 版本闸门放在 PrepareToInstall：此时 {app} 才可用；
// 机器上版本更新就返回一句话中止安装，绝不把新代码回写成旧的。
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  cur: String;
begin
  Result := '';
  cur := InstalledVersion();
  if IsOlder(cur, '{#MyAppVersion}') then
  begin
    Result := '当前已安装 v' + cur + '，比本补丁（v{#MyAppVersion}）新，' +
              '已自动取消，避免把新版回写成旧版。';
  end;
end;









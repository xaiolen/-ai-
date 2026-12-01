; 小莹AI v3.24.17 独立修复补丁：全自动选品跑通 + 三页真实行/主图回灌接通 + 自检登录态识别
; 只覆盖本轮增量文件，不动运行时资源、不动登录态、不动数据库。
; 内置版本闸门：机器上已装的版本比本补丁新时，补丁直接退出，绝不回写旧代码。
#define MyAppName "小莹智能工作台 修复补丁"
#define MyAppVersion "3.24.17"
#define StageDir "D:\_xy_stage_cur"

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
OutputBaseFilename=小莹AI-修复补丁-v3.24.17-全自动选品跑通与三页回灌接通
SetupIconFile={#StageDir}\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=no
CreateUninstallRegKey=no
VersionInfoVersion=3.24.17.0
VersionInfoDescription=小莹AI v3.24.17 修复补丁（真机全自动选品流水线跑通 · 三页后端真实行/主图回灌 WebView2 静态稿接通 · 自检登录态补 fd_tk 凭证识别 · 离线核心回归适配纯规则模式降级断言）

[Files]
Source: "{#StageDir}\xiaoying\__init__.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\selfcheck.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\selftest_core.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\cockpit_host.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\cockpit_web.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\web_actions.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\xiaoying\selection_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "{#StageDir}\docs\pages\lib.html"; DestDir: "{app}\docs\pages"; Flags: ignoreversion
Source: "{#StageDir}\docs\pages\pick.html"; DestDir: "{app}\docs\pages"; Flags: ignoreversion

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

// 清理上一版残留的废弃素材：旧 PNG 背景、旧向导位图、旧宠物形象、旧深色驾驶舱稿
procedure DeleteObsolete();
var
  AppDir: String;
begin
  AppDir := ExpandConstant('{app}');
  DeleteFile(AppDir + '\assets\home_cosmic_bg.png');
  DeleteFile(AppDir + '\assets\wizard_side.bmp');
  DeleteFile(AppDir + '\assets\宠物特写.png');
  DeleteFile(AppDir + '\docs\cockpit\cockpit_legacy.html');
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
    exit;
  end;
  DeleteObsolete();
end;

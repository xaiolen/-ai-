; 小莹AI 精简安装包（v3.23.28）
; 体积大的运行资源不随包：便携 Python、Ollama 本体与模型库、WebView2、Playwright、MiniMind 权重
; 首次启动由 启动.bat → scripts\bootstrap_runtime.ps1 与 run.py 按清单从公开仓库自动下载
#define MyAppName "小莹智能工作台"
#define MyAppVersion "3.23.28"
#define MyAppPublisher "小莹 AI"
#define StageDir "D:\_xy_stage_cur"

[Setup]
AppId={{C4E7B2A1-9D35-4A8C-B6F1-7E2A5C9D3B08}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\XiaoyingAI
DefaultGroupName={#MyAppName}
UsePreviousAppDir=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=D:\_xy_build\安装包
OutputBaseFilename=小莹AI-安装包-v3.23.28-启动与切页提速
SetupIconFile={#StageDir}\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\assets\icon.ico
VersionInfoVersion=3.23.28.0
VersionInfoDescription=小莹智能工作台 精简安装包 v3.23.28（玻璃材质提速 5.7 倍 · 面板 139→24ms）
VersionInfoProductName={#MyAppName}
; 精简包不含大件，无需分卷
DiskSpanning=no

[Messages]
ConfirmUninstall=确认卸载 %1？%n%n接下来会删除你在上一步勾选的内容，删除后无法恢复。是否继续？

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: checkedonce
Name: "startupicon"; Description: "开机自动启动小莹（后台常驻）"; GroupDescription: "启动项："; Flags: unchecked

[InstallDelete]
Type: files; Name: "{app}\xiaoying\mouse_swarm.py"

[Files]
; 只带源码、脚本、界面资源与工具程序。
; py / models / Ollama / WebView2 / Playwright 由客户端首次启动按清单拉取；
; 本机 config.json、浏览器登录态、数据库、日志、缓存一律不打包，避免把上一台机器的状态带到新机器。
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__\*,*.pyc,.gitignore,_build\*,runtime\*,config.json,*.db,*.sqlite,*.log,*.cookie"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\启动.bat"; IconFilename: "{app}\assets\icon.ico"
Name: "{group}\补取运行资源"; Filename: "{app}\补取运行资源.bat"
Name: "{group}\一键自检修复"; Filename: "{app}\自检修复.bat"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\启动.bat"; IconFilename: "{app}\assets\icon.ico"; Tasks: desktopicon

[Run]
; 安装完直接交给首次启动引导（会先取便携 Python，再取其余运行资源）
Filename: "{app}\启动.bat"; Description: "立即启动小莹（首次启动会自动下载运行资源）"; Flags: postinstall nowait skipifsilent shellexec

[Code]
{ 卸载流程：弹出勾选界面，勾什么删什么；全勾＝整个安装目录清空
  界面由 scripts\uninstall_options.ps1 提供（PowerShell 窗体），结果写回临时文件 }

var
  WantRuntime, WantData, WantAll: Boolean;

function KillOwnProcesses(): Boolean;
var
  RC: Integer;
begin
  { 先结束本机这套软件自己的进程，否则 runtime 里的文件被占用会删不掉 }
  Result := Exec('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command "Get-Process pythonw,python,ollama,chrome,msedgewebview2,node -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''*XiaoyingAI*'' } | Stop-Process -Force -ErrorAction SilentlyContinue"',
    '', SW_HIDE, ewWaitUntilTerminated, RC);
end;

function InitializeUninstall(): Boolean;
var
  RC: Integer;
  ChoiceScript, Cmd: String;
begin
  WantRuntime := False;
  WantData := False;
  WantAll := False;

  if UninstallSilent then
  begin
    { 静默卸载＝彻底清干净 }
    WantAll := True;
    Result := True;
    Exit;
  end;

  ChoiceScript := ExpandConstant('{app}') + '\scripts\uninstall_options.ps1';
  if not FileExists(ChoiceScript) then
  begin
    { 界面脚本缺失时按最保守方式：只卸程序，保留资源与数据 }
    Result := True;
    Exit;
  end;

  Cmd := '-NoProfile -ExecutionPolicy Bypass -File "' + ChoiceScript + '" -AppDir "' + ExpandConstant('{app}') + '"';
  RC := -1;
  Exec('powershell.exe', Cmd, '', SW_SHOW, ewWaitUntilTerminated, RC);
  if DirExists('D:\_xy_build\test') then
    SaveStringToFile('D:\_xy_build\test\rc.txt', IntToStr(RC), False);

  { 退出码约定：0 取消 / 1 只卸程序 / 2 删运行资源 / 3 删用户数据 / 4 删资源+数据 / 5 全删 }
  if RC = 1 then
    Result := True
  else if RC = 2 then
  begin
    WantRuntime := True;
    Result := True;
  end
  else if RC = 3 then
  begin
    WantData := True;
    Result := True;
  end
  else if RC = 4 then
  begin
    WantRuntime := True;
    WantData := True;
    Result := True;
  end
  else if RC = 5 then
  begin
    WantAll := True;
    Result := True;
  end
  else
  begin
    { 0 或其他异常值：不卸载，避免误删 }
    Result := False;
  end;
end;
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir: String;
begin
  AppDir := ExpandConstant('{app}');

  if CurUninstallStep = usUninstall then
  begin
    if WantAll or WantRuntime or WantData then
      KillOwnProcesses();
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    if WantAll then
    begin
      { 全删：整个安装目录连根拔掉 }
      DelTree(AppDir, True, True, True);
      Exit;
    end;

    if WantRuntime then
    begin
      DelTree(AppDir + '\py', True, True, True);
      DelTree(AppDir + '\models', True, True, True);
      DelTree(AppDir + '\runtime\ollama', True, True, True);
      DelTree(AppDir + '\runtime\ollama_models', True, True, True);
      DelTree(AppDir + '\runtime\webview2_fixed', True, True, True);
      DelTree(AppDir + '\runtime\ms-playwright', True, True, True);
    end;

    if WantData then
    begin
      DeleteFile(AppDir + '\config.json');
      DelTree(AppDir + '\runtime', True, True, True);
    end;
  end;
end;








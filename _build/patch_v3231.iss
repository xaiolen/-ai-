 ; 小莹AI v3.23.6 独立修复补丁：区域销售额榜 + 五维健康度雷达升级 + 热销榜即时刷新
; 只覆盖改动文件，不动运行时资源、不动登录态、不动数据库；老机器补完即用，不会重新下载已存在的资源。
#define MyAppName "小莹智能工作台 修复补丁"
#define MyAppVersion "3.23.6"

[Setup]
AppId={{9A2F4C33-58B1-4E7D-A6C2-1B7E90D4F5A7}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={localappdata}\Programs\XiaoyingAI
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=D:\_xy_build\补丁
OutputBaseFilename=小莹AI-修复补丁-v3.23.6-区域榜与雷达升级版
SetupIconFile=D:\_xy_stage\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=no
CreateUninstallRegKey=no
VersionInfoVersion=3.23.6.0
VersionInfoDescription=小莹AI v3.23.6 修复补丁（区域销售额榜 + 五维雷达 + 热销榜刷新）

[Files]
Source: "D:\_xy_stage\启动.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage\补取运行资源.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage\自检修复.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage\fetch_assets.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage\run.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\_xy_stage\scripts\bootstrap_runtime.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\remote_assets.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\config.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\app.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\selection_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\profit_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\selection_pipeline.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\mouse_swarm.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\auto_login.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\scripts\uninstall_options.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion

[Run]
Filename: "{app}\启动.bat"; Description: "补丁装好了，立即启动小莹"; Flags: postinstall nowait skipifsilent shellexec unchecked

; 小莹AI v3.23.9 独立修复补丁：全界面玻璃风改造（玻璃 3D 按钮 / 磨砂面板 / 玻璃悬浮球 / 浏览器首页与 API 面板）
; 只覆盖改动文件，不动运行时资源、不动登录态、不动数据库；老机器补完即用。
#define MyAppName "小莹智能工作台 修复补丁"
#define MyAppVersion "3.23.9"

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
OutputBaseFilename=小莹AI-修复补丁-v3.23.9-玻璃质感版
SetupIconFile=D:\_xy_stage\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=no
CreateUninstallRegKey=no
VersionInfoVersion=3.23.9.0
VersionInfoDescription=小莹AI v3.23.9 修复补丁（玻璃风按钮 / 磨砂面板 / 玻璃悬浮球 / 浏览器玻璃首页）

[Files]
Source: "D:\_xy_stage\xiaoying\__init__.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\glass.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\theme.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\app.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\chat_float.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\selection_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\direct_agent_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\traffic_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\pet.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\profit_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\docs\browser_home.html"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "D:\_xy_stage\docs\fastmoss_api_panel.html"; DestDir: "{app}\docs"; Flags: ignoreversion

[Run]
Filename: "{app}\启动.bat"; Description: "补丁装好了，立即启动小莹"; Flags: postinstall nowait skipifsilent shellexec unchecked

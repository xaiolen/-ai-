; 小莹AI v3.23.8 独立修复补丁：妙手风大屏 + 悬浮白球 + 光标箭头 + 利润页换位/滚轮 + 隐藏鼠标开关
; 只覆盖改动文件，不动运行时资源、不动登录态、不动数据库；老机器补完即用。
#define MyAppName "小莹智能工作台 修复补丁"
#define MyAppVersion "3.23.8"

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
OutputBaseFilename=小莹AI-修复补丁-v3.23.8-大屏悬浮球光标利润版
SetupIconFile=D:\_xy_stage\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=no
CreateUninstallRegKey=no
VersionInfoVersion=3.23.8.0
VersionInfoDescription=小莹AI v3.23.8 修复补丁（妙手风大屏 + 悬浮白球 + 光标箭头 + 利润页 + 隐藏鼠标）

[Files]
Source: "D:\_xy_stage\xiaoying\__init__.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\config.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\app.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\selection_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\profit_ui.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\chat_float.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion
Source: "D:\_xy_stage\xiaoying\cursor_layer.py"; DestDir: "{app}\xiaoying"; Flags: ignoreversion

[Run]
Filename: "{app}\启动.bat"; Description: "补丁装好了，立即启动小莹"; Flags: postinstall nowait skipifsilent shellexec unchecked

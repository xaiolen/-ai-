; 小莹AI 修复补丁 v3.23.0：只覆盖源码和入口，不动模型/用户数据
#define MyAppId "{{C4E7B2A1-9D35-4A8C-B6F1-7E2A5C9D3B08}"
#define MyAppName "小莹智能工作台"
#define MyAppVersion "3.23.0"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion} 修复补丁
DefaultDirName={localappdata}\Programs\XiaoyingAI
DefaultGroupName={#MyAppName}
UsePreviousAppDir=yes
PrivilegesRequired=lowest
OutputDir=D:\111111111111\小莹AI-v3.23.0-交付\补丁
OutputBaseFilename=小莹AI-修复补丁
SetupIconFile=D:\XiaoyingAI\assets\icon.ico
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
DisableDirPage=yes
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\assets\icon.ico
CloseApplications=yes
RestartApplications=no

[Files]
Source: "D:\XiaoyingAI\xiaoying\*"; DestDir: "{app}\xiaoying"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pyc,__pycache__\*"
Source: "D:\XiaoyingAI\run.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\selfcheck_run.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\doctor.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\xiaoying_browser_host.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\xiaoying_splash_host.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\run_autopilot.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\run_gateway.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\XiaoyingAI\assets\*"; DestDir: "{app}\assets"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\XiaoyingAI\docs\*"; DestDir: "{app}\docs"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist

[Run]
Filename: "{app}\py\python.exe"; Parameters: "selfcheck_run.py --fix --silent"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated skipifdoesntexist

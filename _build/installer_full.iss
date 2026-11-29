; 小莹AI v3.23.0 一键安装包（含 Python 运行时、Ollama、模型、Playwright 浏览器、修复补丁）
; 安装后自动跑自检；缺文件会调用 repair\小莹AI-修复补丁.exe
#define MyAppName "小莹智能工作台"
#define MyAppVersion "3.23.0"
#define MyAppPublisher "小莹 AI"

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
OutputDir=D:\111111111111\小莹AI-v3.23.0-交付\安装包
OutputBaseFilename=小莹AI-安装包-v3.23.0-全硬件自适配
SetupIconFile=D:\XiaoyingAI\assets\icon.ico
Compression=lzma2/fast
SolidCompression=yes
DiskSpanning=yes
DiskSliceSize=2147483647
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\assets\icon.ico
VersionInfoVersion=3.23.0.0
VersionInfoDescription=小莹智能工作台 一键安装包
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: checkedonce
Name: "startupicon"; Description: "开机自动启动小莹（后台常驻）"; GroupDescription: "启动项："; Flags: unchecked

[Files]
; 主程序、运行时、模型、Playwright、修复补丁全部内置；排除用户浏览器缓存/日志/崩溃包/临时产物
Source: "D:\XiaoyingAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "_build\*,runtime\browser_data\*,runtime\logs\*,runtime\crash\*,runtime\selfcheck\*,runtime\selection\*,runtime\agent_out\*,runtime\web\*,runtime\cache\*,runtime\shared\*,output\*,dist\*,unins000.*,*.pyc,__pycache__\*,*.bad_*"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\启动.bat"
Name: "{group}\一键自检修复"; Filename: "{app}\自检修复.bat"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\启动.bat"; Tasks: desktopicon

[Run]
Filename: "{app}\py\python.exe"; Parameters: "selfcheck_run.py --fix --silent"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated skipifdoesntexist

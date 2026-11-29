; 小莹AI 精简安装包（v3.23.1）
; 体积大的运行资源不再随包：便携 Python、Ollama 本体与模型库、WebView2、Playwright、MiniMind 权重
; 首次启动由 启动.bat → scripts\bootstrap_runtime.ps1 与 run.py 资源向导按清单从公开仓库下载
#define MyAppName "小莹智能工作台"
#define MyAppVersion "3.23.1"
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
OutputDir=D:\_xy_build\安装包
OutputBaseFilename=小莹AI-安装包-v3.23.1-精简版
SetupIconFile=D:\XiaoyingAI\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\assets\icon.ico
VersionInfoVersion=3.23.1.0
VersionInfoDescription=小莹智能工作台 精简安装包（运行资源按需下载）
VersionInfoProductName={#MyAppName}
; 精简包不含大件，无需分卷
DiskSpanning=no

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: checkedonce
Name: "startupicon"; Description: "开机自动启动小莹（后台常驻）"; GroupDescription: "启动项："; Flags: unchecked

[Files]
; 只带源码、脚本、界面资源和配置；py / models / Ollama / WebView2 / Playwright 由客户端按需拉取。
; 用户本机已有的浏览器登录态、数据库、日志、缓存一律不打包、不覆盖。
Source: "D:\XiaoyingAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "_build\*,output\*,dist\*,unins000.*,*.pyc,__pycache__\*,*.bad_*,*.log,*.tmp,py\*,models\*,runtime\ollama\*,runtime\ollama_models\*,runtime\webview2_fixed\*,runtime\ms-playwright\*,runtime\browser_data\*,runtime\splash_webview\*,runtime\web\*,runtime\cache\*,runtime\logs\*,runtime\crash\*,runtime\selfcheck\*,runtime\selection\*,runtime\agent_out\*,runtime\shared\*,runtime\_dl\*,runtime\_meta\*"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\启动.bat"; IconFilename: "{app}\assets\icon.ico"
Name: "{group}\补取运行资源"; Filename: "{app}\补取运行资源.bat"
Name: "{group}\一键自检修复"; Filename: "{app}\自检修复.bat"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\启动.bat"; IconFilename: "{app}\assets\icon.ico"; Tasks: desktopicon

[Run]
; 安装完不自动跑自检（此时可能还缺 Python），直接交给首次启动引导
Filename: "{app}\启动.bat"; Description: "立即启动小莹（首次会下载运行资源）"; Flags: postinstall nowait skipifsilent shellexec

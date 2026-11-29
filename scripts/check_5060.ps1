# 小莹 AI v3.0 · 5060 只读体检（不安装、不下载、不写配置）
# 用法：powershell -ExecutionPolicy Bypass -File scripts\check_5060.ps1
param(
    [string]$Root = "D:\XiaoyingAI\app",
    [string]$OutFile = ""
)
$ErrorActionPreference = "Continue"
$report = [ordered]@{}
$report.time = (Get-Date).ToString("s")
$report.computer = $env:COMPUTERNAME
$report.os = (Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue).Caption
$report.cpu = (Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1).Name
$report.ram_gb = [math]::Round(((Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue).TotalPhysicalMemory / 1GB), 1)

$smi = "C:\Windows\System32\nvidia-smi.exe"
if (Test-Path $smi) {
    $gpu = & $smi --query-gpu=name,memory.total,driver_version,compute_cap --format=csv,noheader 2>$null
    $report.gpu = $gpu
} else {
    $report.gpu = "nvidia-smi not found"
}

$report.disk = Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @("C", "D") } |
    ForEach-Object { [ordered]@{ drive = $_.Name; free_gb = [math]::Round($_.Free / 1GB, 1) } }

$exe = Join-Path "D:\XiaoyingAI\ollama" "ollama.exe"
if (-not (Test-Path $exe)) {
    $hit = Get-ChildItem -Path "D:\XiaoyingAI\ollama" -Filter "ollama.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { $exe = $hit.FullName }
}
$report.ollama_exe = $exe
try {
    $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
    $report.ollama_health = "ok"
    $report.models = @($tags.models | ForEach-Object { [ordered]@{ name = $_.name; size_gb = [math]::Round($_.size / 1GB, 1) } })
} catch {
    $report.ollama_health = "down"
    $report.models = @()
}

$report.sandbox_exe = Test-Path "C:\Windows\System32\WindowsSandbox.exe"
$report.vmconnect_exe = Test-Path "C:\Windows\System32\vmconnect.exe"
$report.mstsc_exe = Test-Path "C:\Windows\System32\mstsc.exe"

$py = Join-Path $Root "py\python.exe"
if (Test-Path $py) {
    $probe = & $py (Join-Path $Root "run_autopilot.py") --probe 2>$null
    try { $report.autopilot_probe = (($probe -join "`n") | ConvertFrom-Json) } catch { $report.autopilot_probe = $probe }
}

$json = $report | ConvertTo-Json -Depth 8
if ($OutFile) {
    $json | Set-Content -Path $OutFile -Encoding UTF8
    Write-Host "报告已写入 $OutFile"
} else {
    $json
}

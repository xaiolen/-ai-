# 小莹 AI v3.10.3 · 便携 Ollama 部署（不写系统 PATH/不写 Program Files）
# 所有文件放在安装目录下；没有 D 盘也能用。
# 用法（用户确认后手动运行）：
#   powershell -ExecutionPolicy Bypass -File scripts\install_5060.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install_5060.ps1 -SkipModel
#   powershell -ExecutionPolicy Bypass -File scripts\install_5060.ps1 -Profile B8 -StartApp

param(
    [string]$Root = "",
    [string]$ModelsDir = "",
    [string]$Profile = "B8",
    [switch]$SkipModel,
    [switch]$SkipMiniMind,
    [switch]$StartApp,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
if (-not $Root) { $Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
if (-not (Test-Path $Root)) { throw "程序目录不存在：$Root" }
$Base = $Root
if (-not $ModelsDir) { $ModelsDir = Join-Path $Base "runtime\ollama_models" }
$OllamaDir = Join-Path $Base "runtime\ollama"
$DownloadDir = Join-Path $Base "runtime\downloads"
$SharedDir = Join-Path $Base "runtime\shared"
$LogDir = Join-Path $Base "runtime\logs"
# 检查安装目录所在磁盘空间；没有 D 盘就自动用 C 盘安装目录。
$drive = (Split-Path -Qualifier $Base)
if (-not (Test-Path "$drive\")) { throw "找不到安装目录所在磁盘 $drive。" }
$freeGB = [math]::Round((Get-PSDrive ($drive.TrimEnd(':'))).Free / 1GB, 1)
if ($freeGB -lt 8) { throw "$drive 盘只剩 ${freeGB}GB，至少需要 8GB（Ollama + 7B 模型 + 余量）。" }
Write-Host "磁盘检查：$drive 可用 ${freeGB}GB" -ForegroundColor Green
foreach ($d in @($Base, $ModelsDir, $OllamaDir, $DownloadDir, $SharedDir, $LogDir)) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

function Find-Ollama {
    $p = Join-Path $OllamaDir "ollama.exe"
    if (Test-Path $p) { return $p }
    $hit = Get-ChildItem -Path $OllamaDir -Filter "ollama.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    return $null
}

function Wait-Ollama([int]$Seconds = 45) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) {
        try {
            $r = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
            return $true
        } catch { Start-Sleep -Seconds 1 }
    }
    return $false
}

if ($Profile -notin @("B8", "B16", "B24", "A")) { throw "Profile 只能是 B8/B16/B24/A，当前 $Profile" }
Write-Host "[1/6] 检查 NVIDIA / 5060" -ForegroundColor Cyan
$smi = "C:\Windows\System32\nvidia-smi.exe"
if (Test-Path $smi) {
    & $smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
} else {
    Write-Host "未找到 nvidia-smi，确认 NVIDIA 驱动已安装。" -ForegroundColor Yellow
}

Write-Host "[2/6] 准备便携 Ollama" -ForegroundColor Cyan
$exe = Find-Ollama
if (-not $exe -or $Force) {
    $zip = Join-Path $DownloadDir "ollama-windows-amd64.zip"
    if (-not (Test-Path $zip) -or $Force) {
        Write-Host "下载 Ollama 便携包（约 1.6GB）..." -ForegroundColor Yellow
        $url = "https://ollama.com/download/ollama-windows-amd64.zip"
        try {
            Start-BitsTransfer -Source $url -Destination $zip -DisplayName "Ollama"
        } catch {
            & curl.exe -L --fail --retry 3 -o $zip $url
        }
    }
    if (-not (Test-Path $zip)) { throw "下载失败：$zip" }
    Write-Host "解压到 $OllamaDir ..."
    if ($Force -and (Test-Path $OllamaDir)) {
        Get-ChildItem $OllamaDir -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    Expand-Archive -Path $zip -DestinationPath $OllamaDir -Force
    $exe = Find-Ollama
}
if (-not $exe) { throw "没有找到 ollama.exe，解压结构可能变了。" }
Write-Host "Ollama: $exe" -ForegroundColor Green

Write-Host "[3/6] 启动本地服务（只绑 127.0.0.1）" -ForegroundColor Cyan
$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_MODELS = $ModelsDir
$env:OLLAMA_KEEP_ALIVE = "30m"
if (-not (Wait-Ollama 2)) {
    $log = Join-Path $LogDir "ollama.log"
    Start-Process -FilePath $exe -ArgumentList "serve" -WorkingDirectory $OllamaDir `
        -RedirectStandardOutput $log -RedirectStandardError (Join-Path $LogDir "ollama.err.log") `
        -WindowStyle Hidden | Out-Null
    if (-not (Wait-Ollama 45)) { throw "Ollama 启动失败，查看 $log" }
}
Write-Host "Ollama 已就绪：http://127.0.0.1:11434" -ForegroundColor Green

Write-Host "[4/6] 准备主模型（B8=3B 回退，B=7B；按显卡/内存选择）" -ForegroundColor Cyan
if (-not $SkipModel) {
    $model = if ($Profile -eq "B8") { "qwen2.5vl:3b" } else { "qwen2.5vl:7b" }
    & $exe pull $model
    if ($LASTEXITCODE -ne 0 -and $model -eq "qwen2.5vl:7b") {
        Write-Host "7B 拉取失败，回退 3B..." -ForegroundColor Yellow
        & $exe pull "qwen2.5vl:3b"
    } elseif ($LASTEXITCODE -ne 0) {
        throw "$model 下载失败，检查网络后重试。"
    }
}

Write-Host "[4.5/6] 注册 MiniMind 动作小脑（64M，约 123MB）" -ForegroundColor Cyan
if (-not $SkipMiniMind) {
    $mm = Join-Path $Root "models\minimind-cua.gguf"
    if (Test-Path $mm) {
        $mf = Join-Path $Root "models\Modelfile.minimind"
        $tpl = @'
FROM __MM__
TEMPLATE """<|im_start|>system
{{ .System }}<|im_end|>
<|im_start|>user
{{ .Prompt }}<|im_end|>
<|im_start|>assistant
<think>

</think>

"""
PARAMETER stop "<|im_end|>"
PARAMETER temperature 0
PARAMETER top_p 0.9
PARAMETER num_ctx 512
'@
        $tpl.Replace("__MM__", ($mm -replace "\\", "/")) | Set-Content -Path $mf -Encoding UTF8
        Push-Location (Split-Path $mm)
        try {
            & $exe create minimind-cua -f $mf | Out-Host
            if ($LASTEXITCODE -eq 0) { Write-Host "MiniMind 已注册为 Ollama 模型 minimind-cua" -ForegroundColor Green }
            else { Write-Host "MiniMind 注册失败（不影响主模型）" -ForegroundColor Yellow }
        } catch { Write-Host "MiniMind 注册失败：$($_.Exception.Message)" -ForegroundColor Yellow }
        finally { Pop-Location }
    } else {
        Write-Host "未找到 $mm，跳过 MiniMind（主模型仍可用）" -ForegroundColor Yellow
    }
}

Write-Host "[5/6] 写入本机配置（B8 端点）" -ForegroundColor Cyan
$cfgPath = Join-Path $Root "config.json"
if (Test-Path $cfgPath) {
    try {
        $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $cfg.active_profile = $Profile
        if (-not $cfg.minimind) {
            $cfg | Add-Member -NotePropertyName minimind -NotePropertyValue ([pscustomobject]@{
                enabled = $true; prefer = $false
                endpoint = "http://127.0.0.1:11434/v1"; model = "minimind-cua"; timeout = 30
            })
        } else {
            $cfg.minimind.enabled = $true
            $cfg.minimind.prefer = $false
            $cfg.minimind.endpoint = "http://127.0.0.1:11434/v1"
            $cfg.minimind.model = "minimind-cua"
        }
        $json = $cfg | ConvertTo-Json -Depth 12
        # 必须无 BOM 写 UTF-8；PowerShell 5.1 的 -Encoding UTF8 会带 BOM
        [IO.File]::WriteAllText($cfgPath, $json, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "已设置 active_profile=$Profile" -ForegroundColor Green
    } catch {
        Write-Host "配置写入失败（可手动在设置页选择 B8）：$($_.Exception.Message)" -ForegroundColor Yellow
    }
} else {
    Write-Host "未找到 $cfgPath；如果是绿色包，请把程序放在 $Root 后重跑本脚本。" -ForegroundColor Yellow
}

Write-Host "[6/6] 自检" -ForegroundColor Cyan
try {
    $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5
    $names = @($tags.models | ForEach-Object { $_.name })
    Write-Host ("已安装模型：" + ($names -join ", ")) -ForegroundColor Green
} catch { Write-Host "模型列表读取失败" -ForegroundColor Yellow }

if ($StartApp) {
    $py = Join-Path $Root "py\pythonw.exe"
    if (Test-Path $py) {
        Start-Process -FilePath $py -ArgumentList "run.py" -WorkingDirectory $Root | Out-Null
        Write-Host "已启动小莹 RPA。" -ForegroundColor Green
    } else {
        Write-Host "没有找到 $py，请从安装包启动。" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "完成。日常启动：scripts\start_b8.ps1" -ForegroundColor Cyan
Write-Host "自主执行：py\python.exe run_autopilot.py --goal `"你的任务`" --target host" -ForegroundColor Cyan

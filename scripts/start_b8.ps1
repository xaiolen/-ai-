# 小莹 AI v3.10.3 · 日常启动 B8（安装目录内便携 Ollama）
# 只启动安装目录 runtime\ollama + 主程序，不写系统目录、不依赖 D 盘。
param(
    [string]$Root = "",
    [string]$Model = "qwen2.5vl:3b",
    [string]$ModelsDir = "",
    [switch]$NoApp
)
$ErrorActionPreference = "Stop"
if (-not $Root) { $Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
if (-not (Test-Path $Root)) { throw "程序目录不存在：$Root" }
$Base = $Root
$OllamaDir = Join-Path $Base "runtime\ollama"
if (-not $ModelsDir) { $ModelsDir = Join-Path $Base "runtime\ollama_models" }
$LogDir = Join-Path $Base "runtime\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Find-Ollama {
    $p = Join-Path $OllamaDir "ollama.exe"
    if (Test-Path $p) { return $p }
    $hit = Get-ChildItem -Path $OllamaDir -Filter "ollama.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    return $null
}
$exe = Find-Ollama
if (-not $exe) { throw "未安装便携 Ollama，先运行 scripts\install_5060.ps1" }

$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_MODELS = $ModelsDir
$env:OLLAMA_KEEP_ALIVE = "30m"
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
} catch {
    Start-Process -FilePath $exe -ArgumentList "serve" -WorkingDirectory $OllamaDir `
        -RedirectStandardOutput (Join-Path $LogDir "ollama.log") `
        -RedirectStandardError (Join-Path $LogDir "ollama.err.log") -WindowStyle Hidden | Out-Null
    $ok = $false
    for ($i = 0; $i -lt 45; $i++) {
        try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null; $ok = $true; break } catch { Start-Sleep 1 }
    }
    if (-not $ok) { throw "Ollama 启动超时，查看 $LogDir\ollama.err.log" }
}

$tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5
$names = @($tags.models | ForEach-Object { $_.name })
if (-not ($names -match [regex]::Escape($Model))) {
    Write-Host "拉取模型 $Model ..." -ForegroundColor Yellow
    & $exe pull $Model
    if ($LASTEXITCODE -ne 0) {
        Write-Host "7B 拉取失败，回退 3B" -ForegroundColor Yellow
        $Model = "qwen2.5vl:3b"
        & $exe pull $Model
    }
}

# MiniMind 动作小脑：已注册就直接用，没注册则从 app\models 里补注册
$tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5
$names = @($tags.models | ForEach-Object { $_.name })
$mmName = "minimind-cua"
if (-not ($names -match [regex]::Escape($mmName))) {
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
        try { & $exe create $mmName -f $mf | Out-Host } catch { Write-Host "MiniMind 注册失败：$($_.Exception.Message)" -ForegroundColor Yellow }
        finally { Pop-Location }
    }
}

Write-Host "模型服务已就绪：http://127.0.0.1:11434  ($Model + $mmName)" -ForegroundColor Green
if (-not $NoApp) {
    $py = Join-Path $Root "py\pythonw.exe"
    if (Test-Path $py) {
        Start-Process -FilePath $py -ArgumentList "run.py" -WorkingDirectory $Root | Out-Null
        Write-Host "已启动小莹 RPA。" -ForegroundColor Green
    } else {
        Write-Host "未找到 $py，请手动启动程序。" -ForegroundColor Yellow
    }
}

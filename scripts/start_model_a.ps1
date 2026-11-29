# 小莹 RPA v2.0 · A 档（CPU 低配）模型启动脚本
# 默认：有 llama-server + 两个 GGUF 就用真实模型；没有就起 mock 端点，先把链路跑通。
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_a.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_a.ps1 -Mock
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_a.ps1 -Real
param(
    [switch]$Mock,
    [switch]$Real,
    [int]$GroundPort = 8080,
    [int]$VisionPort = 8081
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "py\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }

$Llama = $null
$cmd = Get-Command llama-server -ErrorAction SilentlyContinue
if ($cmd) { $Llama = $cmd.Source }
if (-not $Llama) {
    $local = Join-Path $Root "models\llama-server.exe"
    if (Test-Path $local) { $Llama = $local }
}

$GroundModel = Join-Path $Root "models\ui-tars-2b-q4_k_m.gguf"
$VisionModel = Join-Path $Root "models\qwen2.5-vl-3b-q4_k_m.gguf"
$Mmproj = Join-Path $Root "models\qwen2.5-vl-3b-mmproj.gguf"
$HaveReal = (Test-Path $GroundModel) -and (Test-Path $VisionModel) -and (Test-Path $Llama)

function Start-Mock([int]$port, [string]$model) {
    $log = Join-Path $Root "runtime\model_a_$port.log"
    $err = Join-Path $Root "runtime\model_a_$port.err.log"
    New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
    Start-Process -FilePath $Py -ArgumentList @(
        (Join-Path $Root "scripts\mock_model_server.py"), "--port", "$port", "--model", $model
    ) -WorkingDirectory $Root -RedirectStandardOutput $log -RedirectStandardError $err -WindowStyle Hidden
    Write-Host "[A] mock $model -> http://127.0.0.1:$port/v1  (log: $log)" -ForegroundColor Yellow
}

if ($Mock -or -not $HaveReal) {
    if ($Real) {
        Write-Host "[A] 缺少真实模型或 llama-server；需要 models\ui-tars-2b-q4_k_m.gguf、qwen2.5-vl-3b-q4_k_m.gguf、qwen2.5-vl-3b-mmproj.gguf" -ForegroundColor Red
        exit 2
    }
    Write-Host "[A] 未找到完整真实模型，先启动 mock 端点跑通链路（不是真实推理）。" -ForegroundColor Yellow
    Start-Mock $GroundPort "ui-tars-2b"
    Start-Mock $VisionPort "qwen2.5-vl-3b"
    Start-Sleep -Seconds 2
    Write-Host "[A] 端点：ground http://127.0.0.1:$GroundPort/v1  vision/chat http://127.0.0.1:$VisionPort/v1"
    Write-Host "[A] 真实模型就绪后：把两个 GGUF 放进 models\，再运行本脚本（不要 -Mock）。"
    exit 0
}

$logDir = Join-Path $Root "runtime"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Write-Host "[A] 启动真实 llama.cpp：UI-TARS-2B ground=$GroundPort / Qwen2.5-VL-3B vision=$VisionPort"

Start-Process -FilePath $Llama -ArgumentList @(
    "-m", $GroundModel, "-c", "4096", "-ngl", "0",
    "--host", "127.0.0.1", "--port", "$GroundPort", "--alias", "ui-tars-2b"
) -WorkingDirectory $Root -RedirectStandardOutput (Join-Path $logDir "model_a_ground.log") `
  -RedirectStandardError (Join-Path $logDir "model_a_ground.err.log") -WindowStyle Hidden

if (Test-Path $Mmproj) {
    Start-Process -FilePath $Llama -ArgumentList @(
        "-m", $VisionModel, "-mmproj", $Mmproj, "-c", "4096", "-ngl", "0",
        "--host", "127.0.0.1", "--port", "$VisionPort", "--alias", "qwen2.5-vl-3b"
    ) -WorkingDirectory $Root -RedirectStandardOutput (Join-Path $logDir "model_a_vision.log") `
      -RedirectStandardError (Join-Path $logDir "model_a_vision.err.log") -WindowStyle Hidden
} else {
    Write-Host "[A] 缺少 mmproj：Qwen2.5-VL 需要视觉投影文件，视觉端点不会启动。" -ForegroundColor Red
    exit 3
}

Start-Sleep -Seconds 3
Write-Host "[A] 已启动。检查：py\python.exe scripts\check_models.py --profile A"


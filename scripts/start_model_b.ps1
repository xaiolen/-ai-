# 小莹 RPA v2.0 · B 档（NVIDIA 高配）模型启动脚本
# 适合 5090 / 5060 / 3060 等机器；真正推理需要 vLLM + CUDA，不下载、不硬编码显卡。
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_b.ps1 -Mock
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_b.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\start_model_b.ps1 -Single
param(
    [switch]$Mock,
    [switch]$Single,
    [string]$GroundModel = "models/UI-TARS-7B-AWQ",
    [string]$VisionModel = "models/Qwen2.5-VL-7B-Instruct-AWQ",
    [double]$GpuMem = 0.45
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "py\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }
$logDir = Join-Path $Root "runtime"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Start-Mock([int]$port, [string]$model) {
    $log = Join-Path $logDir "model_b_$port.log"
    $err = Join-Path $logDir "model_b_$port.err.log"
    Start-Process -FilePath $Py -ArgumentList @(
        (Join-Path $Root "scripts\mock_model_server.py"), "--port", "$port", "--model", $model
    ) -WorkingDirectory $Root -RedirectStandardOutput $log -RedirectStandardError $err -WindowStyle Hidden
    Write-Host "[B] mock $model -> http://127.0.0.1:$port/v1  (log: $log)" -ForegroundColor Yellow
}

if ($Mock) {
    Start-Mock 8000 "ui-tars-7b-awq"
    Start-Mock 8001 "qwen2.5-vl-7b"
    Start-Sleep -Seconds 2
    Write-Host "[B] mock 端点已起：ground 8000 / vision+chat 8001"
    exit 0
}

$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $smi) {
    Write-Host "[B] 未检测到 nvidia-smi：这台机器没有可用 NVIDIA 驱动/显卡。" -ForegroundColor Red
    Write-Host "[B] 可以先用 -Mock 验证链路；真实 B 档请在 5090/5060/3060 机器上运行。"
    exit 2
}
& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader

$vllm = Get-Command vllm -ErrorAction SilentlyContinue
if (-not $vllm) {
    Write-Host "[B] 未找到 vllm 命令。安装：pip install vllm（需要 CUDA 版 PyTorch，Windows 建议 WSL2/Linux）。" -ForegroundColor Red
    Write-Host "[B] 也可以用 LM Studio / Ollama 等 OpenAI 兼容服务，启动后把设置页端点改成对应地址即可。"
    exit 3
}

function Start-Vllm([string]$model, [int]$port, [string]$served, [double]$util) {
    $log = Join-Path $logDir "model_b_$port.log"
    $err = Join-Path $logDir "model_b_$port.err.log"
    Start-Process -FilePath $vllm.Source -ArgumentList @(
        "serve", $model, "--host", "127.0.0.1", "--port", "$port",
        "--served-model-name", $served, "--quantization", "awq",
        "--gpu-memory-utilization", "$util", "--max-model-len", "8192"
    ) -WorkingDirectory $Root -RedirectStandardOutput $log -RedirectStandardError $err -WindowStyle Hidden
    Write-Host "[B] vLLM $served -> http://127.0.0.1:$port/v1  (log: $log)" -ForegroundColor Green
}

if ($Single) {
    Write-Host "[B] 单模型模式：只启动 Qwen2.5-VL-7B；UI-TARS 定位也走同一端点（精度会降，适合 8GB 显存）。"
    Start-Vllm $VisionModel 8001 "qwen2.5-vl-7b" $GpuMem
    Write-Host "[B] 在设置页把 ground/vision/chat 三个端点都改成 http://127.0.0.1:8001/v1、模型 qwen2.5-vl-7b。"
    exit 0
}

Start-Vllm $GroundModel 8000 "ui-tars-7b-awq" $GpuMem
Start-Vllm $VisionModel 8001 "qwen2.5-vl-7b" $GpuMem
Start-Sleep -Seconds 4
Write-Host "[B] 双模型端点：ground 8000 / vision+chat 8001。检查：py\python.exe scripts\check_models.py --profile B"


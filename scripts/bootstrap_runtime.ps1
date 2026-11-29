# 小莹AI 运行资源引导器：安装包瘦身后，首次启动用它把大件从公开仓库拉下来。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_runtime.ps1 -Package py
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_runtime.ps1 -Package all
#
# 只依赖 Windows 自带组件（curl / .NET / Expand-Archive），不做任何系统改动。
# 全程可断点续传；校验 sha256 通过才解包，失败自动换镜像重试。

param(
    [string]$Package = "py",
    [string]$Root = "",
    [string]$Repo = "xaiolen/xiaoying-assets",
    [string]$Branch = "main",
    [string]$Proxy = ""
)

$ErrorActionPreference = "Continue"

if (-not $Root) {
    $Root = Split-Path -Parent $PSScriptRoot
}
Set-Location $Root
Write-Host "目标目录: $Root"

$dl = Join-Path $Root "runtime\_dl"
New-Item -ItemType Directory -Force -Path $dl | Out-Null
$meta = Join-Path $Root "runtime\_meta"
New-Item -ItemType Directory -Force -Path $meta | Out-Null

# ---- 清单：直连失败自动换镜像 ----
$manifestUrls = @(
    "https://raw.githubusercontent.com/$Repo/$Branch/manifest.json",
    "https://cdn.jsdelivr.net/gh/$Repo@$Branch/manifest.json",
    "https://ghproxy.net/https://raw.githubusercontent.com/$Repo/$Branch/manifest.json",
    "https://ghfast.top/https://raw.githubusercontent.com/$Repo/$Branch/manifest.json"
)

$manifest = $null
foreach ($u in $manifestUrls) {
    try {
        Write-Host "读取清单: $u"
        $tmp = Join-Path $dl "manifest.json"
        & curl.exe -L --fail --silent --show-error --connect-timeout 15 -o $tmp $u 2>$null
        if ($LASTEXITCODE -eq 0 -and (Test-Path $tmp)) {
            $manifest = Get-Content $tmp -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($manifest.packages) { break }
        }
    } catch { }
}
if (-not $manifest -or -not $manifest.packages) {
    Write-Host "清单读取失败，请检查网络（可用 -Proxy http://127.0.0.1:7890）。"
    exit 1
}
Write-Host "清单版本: $($manifest.version)  发布标签: $($manifest.release_tag)"

$tag = $manifest.release_tag
$mirrorPrefixes = @("", "https://ghproxy.net/", "https://ghfast.top/")

function Get-Asset($name, $dest) {
    foreach ($prefix in $mirrorPrefixes) {
        $url = $prefix + "https://github.com/$Repo/releases/download/$tag/$name"
        $curlArgs = @("-L", "--fail", "--retry", "3", "--retry-delay", "3", "-C", "-", "-o", $dest, $url)
        if ($Proxy) { $curlArgs = @("-x", $Proxy) + $curlArgs }
        Write-Host "  下载 $name  $(if($prefix){"via $prefix"}else{"直连"})"
        & curl.exe @curlArgs
        if ($LASTEXITCODE -eq 0 -and (Test-Path $dest)) {
            return $true
        }
    }
    return $false
}

function Get-Sha256($path) {
    return (Get-FileHash -Path $path -Algorithm SHA256).Hash.ToLower()
}

$targets = @()
if ($Package -eq "all") {
    $targets = $manifest.packages
} else {
    foreach ($p in $Package.Split(",")) {
        $id = $p.Trim()
        $hit = $manifest.packages | Where-Object { $_.id -eq $id }
        if ($hit) { $targets += $hit } else { Write-Host "清单里没有包: $id" }
    }
}

$failed = 0
foreach ($pkg in $targets) {
    $id = $pkg.id
    $sizeMB = [math]::Round($pkg.zip_bytes / 1MB, 1)
    Write-Host "== 资源包 $id ($sizeMB MB, $($pkg.parts.Count) 块) -> $($pkg.target)"

    $partFiles = @()
    $i = 0
    $okAll = $true
    foreach ($part in $pkg.parts) {
        $i++
        $dest = Join-Path $dl ("$id.part{0:D3}" -f $i)
        $partFiles += $dest
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -eq $part.size)) {
            Write-Host "  第 $i/$($pkg.parts.Count) 块已存在"
        } else {
            if (-not (Get-Asset -name $part.name -dest $dest)) {
                Write-Host "  第 $i 块下载失败"
                $okAll = $false
                break
            }
        }
        if ($part.sha256) {
            $h = Get-Sha256 $dest
            if ($h -ne $part.sha256) {
                Write-Host "  第 $i 块校验不符，删除重下"
                Remove-Item $dest -Force -ErrorAction SilentlyContinue
                $okAll = $false
                break
            }
        }
    }
    if (-not $okAll) { $failed++; continue }

    # 拼接
    $whole = Join-Path $dl "$id.zip"
    if ((Test-Path $whole) -and ((Get-Item $whole).Length -ne $pkg.zip_bytes)) {
        Remove-Item $whole -Force
    }
    if (-not (Test-Path $whole)) {
        Write-Host "  合并分块..."
        $out = [System.IO.File]::Create($whole)
        try {
            foreach ($pf in $partFiles) {
                $in = [System.IO.File]::OpenRead($pf)
                try { $in.CopyTo($out) } finally { $in.Dispose() }
            }
        } finally { $out.Dispose() }
    }

    if ($pkg.zip_sha256) {
        $h = Get-Sha256 $whole
        if ($h -ne $pkg.zip_sha256) {
            Write-Host "  整体校验失败，删除后重试"
            Remove-Item $whole -Force
            $failed++
            continue
        }
        Write-Host "  校验通过"
    }

    Write-Host "  解压到 $Root"
    try {
        Expand-Archive -Path $whole -DestinationPath $Root -Force
    } catch {
        Write-Host "  解压失败: $($_.Exception.Message)"
        $failed++
        continue
    }

    Remove-Item $whole -Force -ErrorAction SilentlyContinue
    foreach ($pf in $partFiles) { Remove-Item $pf -Force -ErrorAction SilentlyContinue }

    $statePath = Join-Path $meta "assets_state.json"
    $state = @{}
    if (Test-Path $statePath) {
        try { $state = Get-Content $statePath -Raw -Encoding UTF8 | ConvertFrom-Json -AsHashtable } catch { $state = @{} }
    }
    if (-not $state.packages) { $state.packages = @{} }
    $state.packages[$id] = @{ zip_sha256 = $pkg.zip_sha256; at = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") }
    $state | ConvertTo-Json -Depth 6 | Out-File -FilePath $statePath -Encoding UTF8
    Write-Host "  $id 完成"
}

if ($failed -gt 0) {
    Write-Host "有 $failed 个包未完成，可重跑本脚本继续。"
    exit 1
}
Write-Host "全部完成。"
exit 0

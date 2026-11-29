# Xiaoying runtime bootstrapper.
# The installer no longer bundles multi-GB runtime assets; the first launch pulls them
# from the public asset repo described by manifest.json.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_runtime.ps1 -Package py
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_runtime.ps1 -Package all
#   ... -Proxy http://127.0.0.1:7890
#
# Only uses components shipped with Windows (curl.exe / .NET / Expand-Archive).
# Resumable; a package is only unpacked after its sha256 matches.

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
Write-Host "[bootstrap] target dir: $Root"

# ---- auto-detect the Windows system proxy (Clash / v2rayN etc.) ----
# curl does not read the WinINET proxy by itself, and a direct connection to
# github.com usually hangs here, so reuse the system proxy when one is enabled.
if (-not $Proxy) {
    try {
        $reg = Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction SilentlyContinue
        if ($reg -and $reg.ProxyEnable -eq 1 -and $reg.ProxyServer) {
            $srv = [string]$reg.ProxyServer
            if ($srv -match "=") {
                foreach ($piece in $srv.Split(";")) {
                    if ($piece -match "^(https|http)=(.+)$") { $srv = $Matches[2] }
                }
            }
            if ($srv -notmatch "^https?://") { $srv = "http://$srv" }
            $Proxy = $srv
        }
    } catch { }
}
if ($Proxy) { Write-Host "[bootstrap] using system proxy $Proxy" }

$dl = Join-Path $Root "runtime\_dl"
New-Item -ItemType Directory -Force -Path $dl | Out-Null
$meta = Join-Path $Root "runtime\_meta"
New-Item -ItemType Directory -Force -Path $meta | Out-Null

# ---- manifest: direct first, then mirrors ----
$manifestUrls = @(
    "https://raw.githubusercontent.com/$Repo/$Branch/manifest.json",
    "https://cdn.jsdelivr.net/gh/$Repo@$Branch/manifest.json",
    "https://ghproxy.net/https://raw.githubusercontent.com/$Repo/$Branch/manifest.json",
    "https://ghfast.top/https://raw.githubusercontent.com/$Repo/$Branch/manifest.json"
)

$CurlExe = Join-Path $env:SystemRoot "System32\curl.exe"
if (-not (Test-Path $CurlExe)) { $CurlExe = (Get-Command curl.exe -ErrorAction Stop).Source }

$manifest = $null
foreach ($u in $manifestUrls) {
    try {
        Write-Host "[bootstrap] reading manifest: $u"
        $tmp = Join-Path $dl "manifest.json"
        if ($Proxy) { & $CurlExe -x $Proxy -L --fail --silent --show-error --connect-timeout 8 --max-time 20 -o $tmp $u 2>$null } else { & $CurlExe -L --fail --silent --show-error --connect-timeout 8 --max-time 20 -o $tmp $u 2>$null }
        if ($LASTEXITCODE -eq 0 -and (Test-Path $tmp)) {
            $manifest = Get-Content $tmp -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($manifest.packages) { break }
        }
    } catch { }
}
if (-not $manifest -or -not $manifest.packages) {
    Write-Host "[bootstrap] manifest unavailable, check network (or pass -Proxy http://127.0.0.1:7890)."
    exit 1
}
Write-Host "[bootstrap] manifest version $($manifest.version), release tag $($manifest.release_tag)"

$tag = $manifest.release_tag
if ($Proxy) {
    # 有系统代理：直连 GitHub 走代理最快，镜像只做兜底（代理+镜像双重绕路反而更慢）
    $mirrorPrefixes = @("", "https://ghproxy.net/", "https://ghfast.top/")
} else {
    # 无代理：直连常常挂住不回数据，镜像优先，直连兜底
    $mirrorPrefixes = @("https://ghproxy.net/", "https://gh-proxy.com/", "https://ghfast.top/", "")
}

function Get-Sha256($path) {
    # Pure .NET: Get-FileHash lives in a module that is not always resolvable when
    # cmd.exe launches powershell.exe on a machine with an odd PSModulePath.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fs = [System.IO.File]::OpenRead($path)
        try { $bytes = $sha.ComputeHash($fs) } finally { $fs.Dispose() }
    } finally { $sha.Dispose() }
    return (([System.BitConverter]::ToString($bytes) -replace "-", "")).ToLower()
}

function Get-UrlEx { return (Get-Command curl.exe -ErrorAction SilentlyContinue).Source }

function Get-Asset($name, $dest, $expectBytes) {
    foreach ($prefix in $mirrorPrefixes) {
        $url = $prefix + "https://github.com/$Repo/releases/download/$tag/$name"
        # --speed-limit/--speed-time：线路挂住不回数据时 10 秒内主动放弃，换下一个镜像，
        # 免得像以前那样一个死连接把整包卡住十几分钟。
        $curlArgs = @("-L", "--fail", "--progress-bar", "--show-error", "--connect-timeout", "8", "--max-time", "1800", "--retry", "3", "--retry-delay", "2", "--retry-all-errors", "--speed-limit", "10240", "--speed-time", "10", "-C", "-", "-o", $dest, $url)
        if ($Proxy) { $curlArgs = @("-x", $Proxy) + $curlArgs }
        if ($prefix) { Write-Host "[bootstrap]   downloading $name via $prefix" }
        else { Write-Host "[bootstrap]   downloading $name (direct)" }
        & $CurlExe @curlArgs
        if ($LASTEXITCODE -eq 0 -and (Test-Path $dest)) {
            if (-not $expectBytes -or (Get-Item $dest).Length -eq $expectBytes) { return $true }
            Write-Host "[bootstrap]   size mismatch, retry"
        }
    }
    return $false
}

# ---- resolve requested packages ----
$targets = @()
if ($Package -eq "all") {
    foreach ($p in $manifest.packages) { $targets += $p }
} else {
    foreach ($name in $Package.Split(",")) {
        $id = $name.Trim()
        foreach ($p in $manifest.packages) {
            if ([string]$p.id -eq $id) { $targets += $p }
        }
    }
}
if ($targets.Count -eq 0) {
    Write-Host "[bootstrap] nothing to do for: $Package"
    exit 1
}

# ---- existing state (read without -AsHashtable, PowerShell 5.1 compatible) ----
$statePath = Join-Path $meta "assets_state.json"
$packagesState = @{}
if (Test-Path $statePath) {
    try {
        $old = Get-Content $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($old.packages) {
            foreach ($prop in $old.packages.PSObject.Properties) {
                $packagesState[$prop.Name] = $prop.Value
            }
        }
    } catch { $packagesState = @{} }
}

$failed = 0
foreach ($pkg in $targets) {
    $id = [string]$pkg.id
    $sizeMB = [math]::Round($pkg.zip_bytes / 1MB, 1)
    Write-Host "[bootstrap] == package $id ($sizeMB MB, $($pkg.parts.Count) part(s)) -> $($pkg.target)"

    # skip when already installed: recorded sha matches, or target dir already has the expected volume
    $rec = $packagesState[$id]
    if ($rec -and [string]$rec.zip_sha256 -eq [string]$pkg.zip_sha256) {
        Write-Host "[bootstrap]   already installed (state match), skip"
        continue
    }
    $targetPath = Join-Path $Root ([string]$pkg.target)
    if (Test-Path $targetPath) {
        $have = (Get-ChildItem $targetPath -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
        if ($have -and $have -ge $pkg.zip_bytes) {
            Write-Host "[bootstrap]   already installed (folder size), skip"
            $packagesState[$id] = @{ zip_sha256 = [string]$pkg.zip_sha256; adopted = $true; at = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") }
            continue
        }
    }

    $partFiles = @()
    $i = 0
    $okAll = $true
    foreach ($part in $pkg.parts) {
        $i++
        $dest = Join-Path $dl ("{0}.part{1:D3}" -f $id, $i)
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -eq 0)) { Remove-Item $dest -Force }
        $partFiles += $dest
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -eq $part.size)) {
            Write-Host "[bootstrap]   part $i/$($pkg.parts.Count) already present"
        } elseif (-not (Get-Asset $part.name $dest $part.size)) {
            Write-Host "[bootstrap]   part $i download failed"
            $okAll = $false
            break
        }
        if ($part.sha256) {
            if ((Get-Sha256 $dest) -ne $part.sha256) {
                Write-Host "[bootstrap]   part $i checksum mismatch, will retry next run"
                Remove-Item $dest -Force -ErrorAction SilentlyContinue
                $okAll = $false
                break
            }
        }
        if ((Get-Item $dest).Length -ne $part.size) {
            Write-Host "[bootstrap]   part $i size mismatch"
            $okAll = $false
            break
        }
    }
    if (-not $okAll) { $failed++; continue }

    $whole = Join-Path $dl "$id.zip"
    if ((Test-Path $whole) -and ((Get-Item $whole).Length -ne $pkg.zip_bytes)) {
        Remove-Item $whole -Force
    }
    if (-not (Test-Path $whole)) {
        Write-Host "[bootstrap]   merging parts"
        $out = [System.IO.File]::Create($whole)
        try {
            foreach ($pf in $partFiles) {
                $in = [System.IO.File]::OpenRead($pf)
                try { $in.CopyTo($out) } finally { $in.Dispose() }
            }
        } finally { $out.Dispose() }
    }

    if ($pkg.zip_sha256) {
        if ((Get-Sha256 $whole) -ne $pkg.zip_sha256) {
            Write-Host "[bootstrap]   archive checksum mismatch, removed"
            Remove-Item $whole -Force
            $failed++
            continue
        }
        Write-Host "[bootstrap]   checksum ok"
    }

    Write-Host "[bootstrap]   extracting to $Root"
    try {
        # Pure .NET unzip: Expand-Archive depends on the same module subsystem that
        # broke Get-FileHash on this machine. Also guards against path traversal.
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $rootFull = [System.IO.Path]::GetFullPath($Root)
        $zip = [System.IO.Compression.ZipFile]::OpenRead($whole)
        try {
            foreach ($entry in $zip.Entries) {
                $rel = $entry.FullName.Replace("/", "\")
                $target = [System.IO.Path]::GetFullPath((Join-Path $rootFull $rel))
                if (-not $target.StartsWith($rootFull)) { throw "entry escapes target dir: $rel" }
                if ($rel.EndsWith("\")) {
                    if (-not (Test-Path $target)) { New-Item -ItemType Directory -Force -Path $target | Out-Null }
                    continue
                }
                $parent = Split-Path -Parent $target
                if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
            }
        } finally { $zip.Dispose() }
    } catch {
        Write-Host "[bootstrap]   extract failed: $($_.Exception.Message)"
        $failed++
        continue
    }

    Remove-Item $whole -Force -ErrorAction SilentlyContinue
    foreach ($pf in $partFiles) { Remove-Item $pf -Force -ErrorAction SilentlyContinue }

    $packagesState[$id] = @{ zip_sha256 = [string]$pkg.zip_sha256; at = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") }
    Write-Host "[bootstrap]   $id done"
}

@{ packages = $packagesState } | ConvertTo-Json -Depth 6 | Out-File -FilePath $statePath -Encoding UTF8

if ($failed -gt 0) {
    Write-Host "[bootstrap] $failed package(s) incomplete, rerun this script to continue."
    exit 1
}
Write-Host "[bootstrap] all done."
exit 0

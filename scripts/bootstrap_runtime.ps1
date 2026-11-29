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

$manifest = $null
foreach ($u in $manifestUrls) {
    try {
        Write-Host "[bootstrap] reading manifest: $u"
        $tmp = Join-Path $dl "manifest.json"
        & curl.exe -L --fail --silent --show-error --connect-timeout 15 -o $tmp $u 2>$null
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
$mirrorPrefixes = @("", "https://ghproxy.net/", "https://gh-proxy.com/", "https://ghfast.top/")

function Get-Sha256($path) {
    return (Get-FileHash -Path $path -Algorithm SHA256).Hash.ToLower()
}

function Get-Asset($name, $dest, $expectBytes) {
    foreach ($prefix in $mirrorPrefixes) {
        $url = $prefix + "https://github.com/$Repo/releases/download/$tag/$name"
        $curlArgs = @("-L", "--fail", "--retry", "3", "--retry-delay", "3", "-C", "-", "-o", $dest, $url)
        if ($Proxy) { $curlArgs = @("-x", $Proxy) + $curlArgs }
        if ($prefix) { Write-Host "[bootstrap]   downloading $name via $prefix" }
        else { Write-Host "[bootstrap]   downloading $name (direct)" }
        & curl.exe @curlArgs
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
        Expand-Archive -Path $whole -DestinationPath $Root -Force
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

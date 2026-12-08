# 打源码包：只带仓库源码（不含 py/models/runtime/.git/config.json）
$ErrorActionPreference = 'Stop'
$repo = 'D:\小莹AI'
$stage = 'D:\_xy_pack_stage'
$out = 'D:\小莹AI-源码-3.24.66.zip'
# 版本号直接读 xiaoying/__init__.py，免得改完代码忘改脚本名、打出一个旧版本号的新包
$verLine = Select-String -Path (Join-Path $repo 'xiaoying\__init__.py') -Pattern '__version__\s*=\s*"([0-9.]+)"' | Select-Object -First 1
if ($verLine) { $out = "D:\小莹AI-源码-$($verLine.Matches[0].Groups[1].Value).zip" }

if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage | Out-Null

Push-Location $repo
# 已跟踪 + 未被 .gitignore 排除的新文件，一次列全（新加的文件不用再手工登记）
$tracked = git ls-files --cached --others --exclude-standard
Pop-Location

$all = @($tracked)
$skip = @('config.json')
$n = 0
foreach ($rel in $all) {
    $rel = $rel -replace '/', '\'
    if ($skip -contains $rel) { continue }
    $src = Join-Path $repo $rel
    if (-not (Test-Path -LiteralPath $src)) { continue }
    $dst = Join-Path $stage $rel
    $dir = Split-Path $dst -Parent
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    $n++
}

if (Test-Path $out) { Remove-Item $out -Force }
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $out -CompressionLevel Optimal
Remove-Item $stage -Recurse -Force

$size = [math]::Round((Get-Item $out).Length / 1MB, 2)
Write-Output "打包 $n 个文件 -> $out ($size MB)"




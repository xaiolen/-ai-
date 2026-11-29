# 小莹执行节点自签 TLS 证书（Windows / PowerShell 7）
# 用法：
#   pwsh -File scripts\make_node_cert.ps1
#   pwsh -File scripts\make_node_cert.ps1 -DnsName "localhost","192.168.1.10"
param(
    [string]$OutDir = (Join-Path $PSScriptRoot "..\runtime\certs"),
    [string[]]$DnsName = @("localhost", $env:COMPUTERNAME),
    [int]$Days = 825
)

$ErrorActionPreference = "Stop"
$OutDir = [System.IO.Path]::GetFullPath($OutDir)
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$names = @($DnsName | Where-Object { $_ -and $_.Trim() })
if (-not $names) { throw "至少需要一个 -DnsName" }
$cert = New-SelfSignedCertificate `
    -DnsName $names `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -KeyAlgorithm RSA -KeyLength 2048 -KeyExportPolicy Exportable `
    -NotAfter (Get-Date).AddDays($Days) `
    -Subject "CN=xiaoying-node"

$certPath = Join-Path $OutDir "node-cert.pem"
$keyPath = Join-Path $OutDir "node-key.pem"

$b64 = [Convert]::ToBase64String($cert.RawData, [Base64FormattingOptions]::InsertLineBreaks)
$pem = "-----BEGIN CERTIFICATE-----`n$b64`n-----END CERTIFICATE-----`n"
[System.IO.File]::WriteAllText($certPath, $pem, [System.Text.UTF8Encoding]::new($false))

$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
if (-not $rsa) { throw "证书没有可导出的私钥" }
$pkcs8 = $rsa.ExportPkcs8PrivateKey()
$kb64 = [Convert]::ToBase64String($pkcs8, [Base64FormattingOptions]::InsertLineBreaks)
$kpem = "-----BEGIN PRIVATE KEY-----`n$kb64`n-----END PRIVATE KEY-----`n"
[System.IO.File]::WriteAllText($keyPath, $kpem, [System.Text.UTF8Encoding]::new($false))

Write-Host "证书已生成："
Write-Host "  $certPath"
Write-Host "  $keyPath"
Write-Host "  SAN: $($names -join ', ')"
Write-Host "  Thumbprint: $($cert.Thumbprint)"
Write-Host ""
Write-Host "启动节点："
Write-Host "  py\python.exe scripts\xiaoying_node_agent.py --host 0.0.0.0 --port 8790 --token 你的令牌 --tls-cert `"$certPath`" --tls-key `"$keyPath`" --allow-ip 192.168.1.0/24"
Write-Host ""
Write-Host "主控端 URL 用 https://localhost:8790 或 https://<本机IP>:8790；自签证书可把 CA 填 node-cert.pem，或内网临时取消“校验 TLS 证书”。"

# 小莹智能工作台 · 卸载选项窗体
# 由安装器的卸载器调用：用户勾选要一并删除的内容，结果用进程退出码回传。
# 退出码：0 取消 / 1 只卸程序 / 2 删运行资源 / 3 删用户数据 / 4 删资源+数据 / 5 全删
param(
    [string]$OutFile = "$env:TEMP\xiaoying_uninst_choice.txt",
    [string]$AppDir = '',
    [switch]$AutoAll,
    [switch]$AutoCancel
)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function LogLine([string]$msg) {
    try {
        $line = ('{0:HH:mm:ss.fff} {1}' -f (Get-Date), $msg)
        Add-Content -Path "$env:TEMP\xiaoying_uninst_log.txt" -Value $line -Encoding UTF8
    } catch {}
}

function Write-Result([string]$text) {
    try {
        $dir = Split-Path -Parent $OutFile
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        Set-Content -Path $OutFile -Value $text -Encoding Ascii -NoNewline
    } catch {}
}

LogLine ('script start, AppDir=' + $AppDir)

if ($AutoAll) { Write-Result 'all=1;runtime=1;data=1'; LogLine 'autoall -> 5'; exit 5 }
if ($AutoCancel) { Write-Result 'cancel'; LogLine 'autocancel -> 0'; exit 0 }

$script:code = 0

# 估算可删除的体积，让用户知道自己在删什么
$runtimeBytes = 0
foreach ($sub in @('py', 'models', 'runtime\ollama', 'runtime\ollama_models', 'runtime\webview2_fixed', 'runtime\ms-playwright')) {
    if ($AppDir -and (Test-Path $AppDir)) {
        $p = Join-Path $AppDir $sub
        if (Test-Path $p) {
            $runtimeBytes += (Get-ChildItem -LiteralPath $p -Recurse -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
        }
    }
}
if ($runtimeBytes -ge 1GB) { $runtimeText = '{0:N1} GB' -f ($runtimeBytes / 1GB) }
elseif ($runtimeBytes -gt 0) { $runtimeText = '{0:N0} MB' -f ($runtimeBytes / 1MB) }
else { $runtimeText = '约 5.5 GB' }

$form = New-Object System.Windows.Forms.Form
$form.Text = '小莹智能工作台 · 卸载'
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.ClientSize = New-Object System.Drawing.Size(508, 320)
$font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
$fontSmall = New-Object System.Drawing.Font('Microsoft YaHei UI', 8)
$form.Font = $font

$lblIntro = New-Object System.Windows.Forms.Label
$lblIntro.Text = '程序本体会被卸载。下面勾选的内容会一并彻底删除，删除后无法恢复：'
$lblIntro.Location = New-Object System.Drawing.Point(18, 16)
$lblIntro.Size = New-Object System.Drawing.Size(470, 22)

$chkRuntime = New-Object System.Windows.Forms.CheckBox
$chkRuntime.Text = "运行资源（$runtimeText）：便携 Python、本地模型库、Ollama、内置浏览器内核"
$chkRuntime.Location = New-Object System.Drawing.Point(18, 50)
$chkRuntime.Size = New-Object System.Drawing.Size(470, 40)

$chkData = New-Object System.Windows.Forms.CheckBox
$chkData.Text = '用户数据：配置文件、浏览器登录态、对话与选品历史、日志和缓存'
$chkData.Location = New-Object System.Drawing.Point(18, 96)
$chkData.Size = New-Object System.Drawing.Size(470, 40)

$chkAll = New-Object System.Windows.Forms.CheckBox
$chkAll.Text = '全部删除：整个安装目录清空，一个文件都不留（含以上全部）'
$chkAll.Location = New-Object System.Drawing.Point(18, 142)
$chkAll.Size = New-Object System.Drawing.Size(470, 24)

$lblHint = New-Object System.Windows.Forms.Label
$lblHint.Text = '什么都不勾＝只卸载程序文件，保留下载的运行资源和你自己的数据；下次装回来还在原处，可直接用。'
$lblHint.Location = New-Object System.Drawing.Point(18, 178)
$lblHint.Size = New-Object System.Drawing.Size(470, 44)
$lblHint.Font = $fontSmall
$lblHint.ForeColor = [System.Drawing.Color]::Gray

$btnOk = New-Object System.Windows.Forms.Button
$btnOk.Text = '确认卸载'
$btnOk.Location = New-Object System.Drawing.Point(262, 250)
$btnOk.Size = New-Object System.Drawing.Size(110, 30)

$btnCancel = New-Object System.Windows.Forms.Button
$btnCancel.Text = '取消'
$btnCancel.Location = New-Object System.Drawing.Point(380, 250)
$btnCancel.Size = New-Object System.Drawing.Size(104, 30)

$form.Controls.AddRange(@($lblIntro, $chkRuntime, $chkData, $chkAll, $lblHint, $btnOk, $btnCancel))

$chkAll.add_Click({
    if ($chkAll.Checked) { $chkRuntime.Checked = $true; $chkData.Checked = $true }
    LogLine ('chkAll clicked -> ' + $chkAll.Checked)
})

$btnOk.add_Click({
    LogLine 'btnOk clicked'
    $all = [int]$chkAll.Checked
    $rt = [int]($chkRuntime.Checked -or $chkAll.Checked)
    $dt = [int]($chkData.Checked -or $chkAll.Checked)
    Write-Result "all=$all;runtime=$rt;data=$dt"
    if ($all -eq 1) { $script:code = 5 }
    elseif ($rt -eq 1 -and $dt -eq 1) { $script:code = 4 }
    elseif ($rt -eq 1) { $script:code = 2 }
    elseif ($dt -eq 1) { $script:code = 3 }
    else { $script:code = 1 }
    LogLine ('btnOk result all=' + $all + ' rt=' + $rt + ' dt=' + $dt + ' code=' + $script:code)
    $form.Close()
})

$btnCancel.add_Click({
    LogLine 'btnCancel clicked'
    Write-Result 'cancel'
    $script:code = 0
    $form.Close()
})

$form.add_FormClosing({
    LogLine ('form closing, tag=' + $form.Tag + ' code=' + $script:code)
})

$null = $form.ShowDialog()
LogLine ('showdialog returned, final code=' + $script:code)
exit $script:code

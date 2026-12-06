# tools/migrate_cache.ps1 — 维护窗一键：把 data/cache 迁到本地盘 + 原地 junction。
#
# 为什么是 .ps1：它要停掉正在用 data/cache 的服务（deck / watcher / 正在跑的日链），
# 迁完再拉起 —— 这些是进程级操作；真正的复制/对账/切换/回滚由 tools/migrate_dir.py 完成。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\migrate_cache.ps1 -DryRun
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\migrate_cache.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\migrate_cache.ps1 -Target D:\DSHQ-runtime\data_cache
#
# 退出码：0 成功；2 预检失败（未动数据）；3 仍有进程占用；4/5/6/7 = migrate_dir 的失败阶段（已自动回滚）。
# 日志：logs/migrate_cache_<ts>.log
<#
  ★2026-11-18 修：本文件最初把 Python 的 r"""...""" 文档字符串当成头注释写进 .ps1 ——
  PowerShell 不认这个语法，会把它当命令解析，导致 -DryRun 等参数错位（实测把 -DryRun 绑成了
  $Target 的字符串值，dry-run 竟真的去停服务）。改成 PowerShell 的 # / <# #> 注释。
#>
param(
    [string]$Target = 'D:\DSHQ-runtime\data_cache',
    [switch]$Apply,
    [switch]$Force
)

$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $root '.venv\Scripts\python.exe'
$ts = Get-Date -Format 'yyyyMMdd_HHmmss'
$log = Join-Path $root "logs\migrate_cache_$ts.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log -Parent) | Out-Null

function L([string]$m) {
    $line = ("{0} {1}" -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $m)
    $line | Tee-Object -FilePath $log -Append | Out-Null
    Write-Host $line
}

function Stop-Deck {
    $c = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) {
        L "停 deck（pid=$($c.OwningProcess)）"
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 3
    }
}

function Stop-Watcher {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'pipeline_watcher\.py' } |
        ForEach-Object { L "停 watcher（pid=$($_.ProcessId)）"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

function Wait-PythonIdle([int]$maxMin = 30) {
    $deadline = (Get-Date).AddMinutes($maxMin)
    while ((Get-Date) -lt $deadline) {
        $n = (Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
              Where-Object { $_.CommandLine -like "*$root*" } | Measure-Object).Count
        if ($n -eq 0) { return $true }
        Start-Sleep -Seconds 15
    }
    return $false
}

function Start-Services {
    $listen = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
    if ($listen) {
        L "deck 已在运行，跳过拉起"
        return
    }
    $env:NO_PROXY = '*'
    Start-Process -FilePath $py -ArgumentList '-X', 'utf8', (Join-Path $root 'deck\deck_server.py') `
        -WorkingDirectory $root -WindowStyle Hidden
    Start-Process -FilePath $py -ArgumentList '-X', 'utf8', (Join-Path $root 'scripts\pipeline_watcher.py') `
        -WorkingDirectory $root -WindowStyle Hidden
    Start-Sleep -Seconds 15
    $p = (Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1).OwningProcess
    L "服务已拉起：deck pid=$p"
}

L "=== migrate_cache 开始（target=$Target apply=$Apply）==="

# 0) 预检（dry-run 只报告，不碰服务）
& $py -B -X utf8 (Join-Path $root 'tools\migrate_dir.py') --path data/cache --target $Target --dry-run 2>&1 | ForEach-Object { L $_ }
if (-not $Apply) { L "dry-run 结束（未停服务、未复制；真要迁移请加 -Apply）"; exit 0 }

# 1) 停服务
Stop-Deck
Stop-Watcher
if (-not (Wait-PythonIdle 30)) {
    if (-not $Force) {
        L "✗ 仍有进程在用仓内 python（30min 未退出）。--Force 可强停（风险：正在跑的步骤失败）"
        Start-Services
        exit 3
    }
    L "⚠ --Force：强停所有仓内 python 进程"
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$root*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 5
}

# 2) 迁移（复制 → sha256 对账 → 改名备份 → junction → 冒烟；失败自动回滚）
& $py -B -X utf8 (Join-Path $root 'tools\migrate_dir.py') --path data/cache --target $Target --apply 2>&1 | ForEach-Object { L $_ }
$rc = $LASTEXITCODE
L "migrate_dir rc=$rc"

# 3) 无论如何把服务拉起来
Start-Services
if ($rc -ne 0) {
    L "✗ 迁移失败（rc=$rc）：数据目录未切换或已回滚；看上面的日志与 D:\DSHQ-runtime 残留目录"
    exit $rc
}
L "=== migrate_cache 完成：data/cache → $Target（junction 已生效）==="
exit 0

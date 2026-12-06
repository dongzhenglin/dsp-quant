# -*- coding: utf-8 -*-
<#
  双机 LAN 定时同步入口（A 机计划任务 DSHQuant-LAN-Sync 每 10 分钟调用）。★本文件必须 UTF-8 with BOM。
  策略（2026-11-06 定；2026-11-07 修复）：
    · 拉：整仓对账后从 B 拉取（A 追平 B）—— --direction pull，永不反向覆盖 B。
    · 推：仅在显式 -Push 时对 tools / docs / config 做 push（A 拥有这些目录的写权）。
  历史坑：
    · 2026-11-07 原第 31 行 Substring 越界：先 -replace 压平再按「压平前」的长度截断，
      CRLF→空格使串变短 ⇒ ArgumentOutOfRangeException（参数名: length）。已改为先压平后取 Min。
    · 原调用传了 sync_guard.py 不支持的 --direction / --push-new-only ⇒ 每次 rc=2（usage 报错）。
      sync_guard.py 本轮新增 --direction {both,push,pull}；本脚本显式传 pull / push。
    · 原 push 段未受 -Push 开关控制（默认也会推），已改为默认不推。
  日志：logs\sync_guard\lan_sync_task.log
#>
[CmdletBinding()]
param(
    [string]$Peer = 'homepc',
    [switch]$Push,
    [int]$PullMax = 200,
    [int]$PushMax = 50,
    # ★2026-11-17：precheck 要扫 8 万+ 文件（实测 145s），每 10 分钟跑一次太浪费；
    #   同一窗口内重复跑结果不会变（重复文件只会在云同步下载后新增）⇒ 默认 60 分钟内只跑一次。
    [int]$PrecheckEveryMin = 60
)

$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $root '.venv\Scripts\python.exe'
$g = Join-Path $PSScriptRoot 'sync_guard.py'
$log = Join-Path $root 'logs\sync_guard\lan_sync_task.log'
$logDir = Split-Path $log -Parent
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }

function L([string]$m) {
    ("{0} {1}" -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $m) | Out-File -Append -Encoding utf8 -FilePath $log
}

function Flat([object]$s, [int]$n) {
    $t = (($s | Out-String) -replace "`r?`n", ' ').Trim()
    if ($t.Length -le $n) { return $t }
    return $t.Substring(0, $n)
}

L "=== run start (peer=$Peer push=$Push) ==="

# 0) 前置校验：云同步下来的重复命名文件先隔离（只动内容完全一致的副本）
#    ★2026-11-17：按 PrecheckEveryMin 节流（日志里最近一条 PRECHECK 在窗口内 ⇒ 跳过本次扫描）。
$lastPre = $null
try {
    $lastPre = Get-Content -Path $log -Tail 400 -Encoding utf8 -ErrorAction SilentlyContinue |
        Where-Object { $_ -match 'PRECHECK ' } | Select-Object -Last 1
} catch { }
$preAgeMin = $null
if ($lastPre -and $lastPre -match '^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)') {
    try {
        $preT = [datetime]::ParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss', $null)
        $preAgeMin = [int]((Get-Date) - $preT).TotalMinutes
    } catch { }
}
if ($null -ne $preAgeMin -and $preAgeMin -lt $PrecheckEveryMin) {
    L ("PRECHECK skipped（{0} 分钟前跑过，窗口 {1} 分钟；要强制跑加 -PrecheckEveryMin 0）" -f $preAgeMin, $PrecheckEveryMin)
} else {
    $preOut = & $py $g precheck --apply --show 0 2>&1 | Out-String
    # ★2026-11-17 修（业主截图：`lan_sync.ps1:45` 「索引和长度必须引用该字符串内的位置。参数名: length」）：
    #   原写法 `($preOut -replace "`r?`n", ' ').Substring(0, [Math]::Min(400, $preOut.Length))` ——
    #   先压平再按**压平前**的长度截断；CRLF 变单空格后串变短 ⇒ 越界。改走 Flat()（先压平、再按自身长度取 Min），
    #   与下面 PULL/PUSH/PLAN 三处口径统一。同类自伤在本文件头 2026-11-07 已记过一次（被同步回退，本轮补回）。
    L ("PRECHECK " + (Flat $preOut 400))
}

# 1) 先拉：A 追平 B（B 关机/不在同一 LAN ⇒ sync_guard 返回 3，本轮按设计跳过，不刷 traceback）
$pullOut = & $py -X utf8 $g apply --peer $Peer --direction pull --max-files $PullMax 2>&1
$pullRc = $LASTEXITCODE
if ($pullRc -eq 3) {
    L ("PULL SKIP rc=3（对端 $Peer 不可达） " + (Flat $pullOut 200))
    L "=== run end ==="
    exit 0
}
L ("PULL rc=$pullRc " + (Flat $pullOut 600))

# 2) 再推：仅在 -Push 时
if ($Push) {
    foreach ($sc in @('tools', 'docs', 'config')) {
        $pushOut = & $py -X utf8 $g apply --peer $Peer --direction push --scope $sc --max-files $PushMax 2>&1
        $pushRc = $LASTEXITCODE
        L ("PUSH $sc rc=$pushRc " + (Flat $pushOut 400))
    }
} else {
    L "PUSH skipped (-Push off)"
}

# 3) 对账快照
$planOut = & $py -X utf8 $g plan --peer $Peer 2>&1
$planRc = $LASTEXITCODE
if ($planRc -eq 3) {
    L ("PLAN SKIP rc=3（对端 $Peer 不可达） " + (Flat $planOut 200))
    L "=== run end ==="
    exit 0
}
try {
    $j = ($planOut | Out-String) | ConvertFrom-Json
    L ("PLAN local={0} peer={1} push={2} pull={3} conflict={4} newer_local={5} newer_peer={6}" -f `
        $j.local_files, $j.peer_files, $j.counts.push, $j.counts.pull, $j.counts.conflict, $j.counts.newer_local, $j.counts.newer_peer)
} catch {
    L ("PLAN parse failed rc=$planRc " + (Flat $planOut 200))
}

L "=== run end ==="

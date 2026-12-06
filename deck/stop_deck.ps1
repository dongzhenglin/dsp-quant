# -*- coding: utf-8 -*-
<#
   ★本文件必须保存为 **UTF-8 with BOM**：Windows PowerShell 5.1 对无 BOM 的 .ps1 按 ANSI(GBK)
     解码 ⇒ 中文注释会变乱码并把脚本解析坏（实测报 "Missing ')' in function parameter list"）。
     改动本文件后请确认首三字节为 EF BB BF。
.SYNOPSIS
  停止 Deck（默认 8787）：按**监听 PID** 终止 → 等端口真正释放 → 超时报错（非零退出）。
.DESCRIPTION
  与 deck\start_deck_detached.ps1 配套，落实本仓既有的「Deck 重启纪律」：
    Stop-Process -Id <8787 监听 PID> -Force  →  等待端口释放  →  （再）分离启动
  实现要点：
    · **按端口找 PID**（不是按进程名）：Windows 允许 SO_REUSEADDR 双绑，按名字杀可能漏；
      按 `Get-NetTCPConnection -LocalPort 8787 -State Listen` 与 ensure_deck.py 的口径一致。
    · **默认只杀 python**：端口被别的程序占用时直接拒绝（打印它是什么），避免误杀；
      确认要杀用 -Any。
    · **先礼后兵**：先 `Stop-Process`（不带 -Force，投递关闭请求），等 GraceSec；
      控制台程序通常没有消息循环 ⇒ 收不到，再升级 `Stop-Process -Force`（TerminateProcess）。
      这一点本仓纪律里已有先例（ensure_deck.py 里 taskkill 报 Access denied → 回退 -Force）。
    · **必须等到端口真释放**：端口还在听就返回成功 = 下一次启动会绑不上（双实例/抢端口）。
  退出码：0=已停（含"本来就没在听"的幂等情形）；1=清理后端口仍被占用 / 杀不掉 / 占位者不是 python。
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File deck\stop_deck.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 8787,
    [int]$GraceSec = 3,
    [int]$TimeoutSec = 20,
    [switch]$Any                       # 允许杀掉"不是 python"的占位进程（默认拒绝）
)

$ErrorActionPreference = 'Stop'

function Get-ListenerPid {
    param([int]$P)
    $pids = @()
    try {
        $pids = @(Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue |
                  Select-Object -ExpandProperty OwningProcess -Unique)
    } catch { }
    if (-not $pids) {
        try {
            $ns = netstat -ano | Select-String -Pattern (":$P\s+.*LISTENING")
            foreach ($ln in $ns) {
                $m = [regex]::Match($ln.ToString().Trim(), '(\d+)\s*$')
                if ($m.Success -and $m.Groups[1].Value -ne '0') { $pids += [int]$m.Groups[1].Value }
            }
        } catch { }
    }
    return @($pids | Where-Object { $_ -gt 0 } | Select-Object -Unique)
}

$pids = Get-ListenerPid -P $Port
if ($pids.Count -eq 0) {
    Write-Host "[stop_deck] 端口 $Port 未在监听 → 幂等退出（无需处理）"
    exit 0
}

# ── 身份核对：默认只对 python 下手，防止误杀 ──────────────────────────────────
$procs = @()
foreach ($p in $pids) {
    $pr = Get-Process -Id $p -ErrorAction SilentlyContinue
    if ($pr) { $procs += $pr }
}
if ($procs.Count -eq 0) {
    Write-Host "[stop_deck] 端口 $Port 由 PID=$($pids -join ',') 占用，但进程已不存在（端口正在释放）"
}
foreach ($pr in $procs) {
    $path = ''
    try { $path = $pr.Path } catch { }
    Write-Host ("[stop_deck] 占位: PID={0} name={1} start={2} path={3}" -f `
        $pr.Id, $pr.ProcessName, $(try { $pr.StartTime } catch { '?' }), $path)
}
$foreign = @($procs | Where-Object { $_.ProcessName -notmatch '^python' })
if ($foreign.Count -gt 0 -and -not $Any) {
    Write-Host "[stop_deck] 失败：端口 $Port 的占位者不是 python（$($foreign.ProcessName -join ',')）。" -ForegroundColor Red
    Write-Host "[stop_deck] 拒绝误杀；确认要停它请加 -Any。" -ForegroundColor Red
    exit 1
}

# ── 先礼后兵 ─────────────────────────────────────────────────────────────────
foreach ($pr in $procs) {
    try { Stop-Process -Id $pr.Id -ErrorAction Stop; Write-Host "[stop_deck] 已投递关闭请求 PID=$($pr.Id)" }
    catch { Write-Host "[stop_deck] 关闭请求失败 PID=$($pr.Id): $($_.Exception.Message)" }
}
for ($i = 0; $i -lt ($GraceSec * 2); $i++) {
    if ((Get-ListenerPid -P $Port).Count -eq 0) { break }
    Start-Sleep -Milliseconds 500
}
$left = Get-ListenerPid -P $Port
if ($left.Count -gt 0) {
    Write-Host "[stop_deck] $GraceSec 秒内未退出 → 强制终止 PID=$($left -join ',')"
    foreach ($p in $left) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
}

# ── 必须等到端口真正释放 ─────────────────────────────────────────────────────
$deadline = (Get-Date).AddSeconds($TimeoutSec)
while ((Get-Date) -lt $deadline) {
    if ((Get-ListenerPid -P $Port).Count -eq 0) {
        Write-Host "[stop_deck] OK 端口 $Port 已释放（已无 LISTEN 套接字）"
        exit 0
    }
    Start-Sleep -Milliseconds 500
}
$still = Get-ListenerPid -P $Port
Write-Host "[stop_deck] 失败：$TimeoutSec 秒后端口 $Port 仍被 PID=$($still -join ',') 监听。" -ForegroundColor Red
Write-Host "[stop_deck] 排查：可能是另一个进程（双实例）或权限不足（需要管理员）。" -ForegroundColor Red
exit 1

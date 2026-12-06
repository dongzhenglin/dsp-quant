# -*- coding: utf-8 -*-
<#
   ★本文件必须保存为 **UTF-8 with BOM**：Windows PowerShell 5.1 对无 BOM 的 .ps1 按 ANSI(GBK)
     解码 ⇒ 中文注释变乱码并把脚本解析坏（实测报 "Missing ')' in function parameter list"）。
     改动后请确认首三字节为 EF BB BF。
.SYNOPSIS
  以**真分离进程**方式启动 Deck（默认 127.0.0.1:8787）；启动它的作业/终端被结束，Deck 仍在。
.DESCRIPTION
  ★为什么需要它（2026-10-06 本会话实测的运维缺陷）：
    启动器（仓根下的 `_deck_start.cmd`）的前台写法是 `python -u deck\deck_server.py`。
    把这条 cmd 放在**受管后台作业的前台**里跑，作业一结束 Deck 随之退出 ⇒ 8787 消失（已复现）。

  ★★两种"分离"方式的实测差别（本机 canary 实验：同一作业里各起一个 ping 长生进程，再强杀该作业）：
    · `Start-Process -FilePath cmd.exe -ArgumentList '/c',<launcher> -WindowStyle Hidden`
        → 进程是本作业的**子进程**（ParentProcessId = 作业里的 powershell）⇒ 作业被强杀时
          **一起被杀**（实测 canary PID 8344 消失、用它起的 Deck 也消失）。它只能扛"调用方正常退出"。
    · `Win32_Process.Create`（WMI，本脚本默认）
        → 进程由 **WmiPrvSE.exe** 创建（ParentProcessId = WmiPrvSE），**不在调用方作业对象/进程树里**
          ⇒ 作业被强杀后仍存活（实测 canary PID 9988 存活；用它起的 Deck 亦存活）。
          配 `Win32_ProcessStartup.ShowWindow = 0` 隐藏控制台（实测 MainWindowHandle=0，无黑框）。
    ⇒ 默认走 WMI；`-Mechanism startprocess` 仅在 WMI 不可用时兜底，并**明确警告**其局限。

  ★与仓内既有实现的关系（优先复用，不另造一套）：
    · `deck/ensure_deck.py` 已是"健康检查 + 清理旧实例 + 拉起 + 等就绪 + 写日志"的**守护**实现
      （计划任务 LWQuant-DeckGuard 调用）。本脚本**不重写**它：本脚本只做"单次、幂等、可观测、
      失败非零退出"的**启动入口**，健康自愈仍归 ensure_deck.py；就绪判据（端口在听 + `GET /` 200）
      与它一致。★不要用 `schtasks /run /tn LWQuant-DeckGuard` 来拉 Deck：ensure_deck.py 会顺带跑
      scripts/ensure_harness.py 守护 :3080，而本会话宿主就是 :3080（禁止触发）。
    · 仓外启动器（仓根下的 `_deck_start.cmd`）**只调用、不修改**；不存在时回退直启 `deck_server.py`。

  退出码：0=已在监听(健康,幂等) 或 启动成功；2=端口被占但服务不健康；3=端口被非 Deck 进程占用/清理失败；
          4=python 与启动器都缺失；5=启动失败（超时未就绪，附日志尾部）。
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File deck\start_deck_detached.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File deck\start_deck_detached.ps1 -Force   # 占位者不健康时先清掉
#>
[CmdletBinding()]
param(
    [int]$Port = 8787,
    [int]$WaitSec = 90,
    [ValidateSet('wmi', 'startprocess')][string]$Mechanism = 'wmi',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot                 # deck/ 的上一级 = 仓库根
$Launcher = Join-Path $Repo '_deck_start.cmd'           # ★仓外启动器：只**调用**，绝不修改
$LogFile = Join-Path $Repo 'logs\deck_agent.log'         # 未就绪时只读它的尾部
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
$Server = Join-Path $Repo 'deck\deck_server.py'

function Get-ListenerPid {
    param([int]$P)
    $pids = @()
    try {
        $pids = @(Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue |
                  Select-Object -ExpandProperty OwningProcess -Unique)
    } catch { }
    if (-not $pids) {                                    # 兜底：netstat（老系统/无该 cmdlet）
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

function Test-HttpOk {
    param([int]$P, [string]$Path = '/', [int]$Timeout = 8)
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$P$Path" -TimeoutSec $Timeout -UseBasicParsing
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

function Start-DetachedWmi {
    param([string]$CmdLine, [string]$WorkDir)
    $si = ([wmiclass]'Win32_ProcessStartup').CreateInstance()
    $si.ShowWindow = 0                                   # 0 = SW_HIDE（无黑框，同仓内既有约定）
    $r = ([wmiclass]'Win32_Process').Create($CmdLine, $WorkDir, $si)
    if ($null -eq $r -or $r.ReturnValue -ne 0) {
        throw "Win32_Process.Create 返回 $($r.ReturnValue)（WMI 不可用/被策略禁止）"
    }
    return [int]$r.ProcessId
}

Write-Host "[start_deck] 目标 http://127.0.0.1:$Port/  mechanism=$Mechanism  repo=$Repo"

# ── ① 幂等：已在监听就不发第二个实例 ───────────────────────────────────────────
$have = Get-ListenerPid -P $Port
if ($have.Count -gt 0) {
    if (Test-HttpOk -P $Port) {
        Write-Host "[start_deck] 已在监听 PID=$($have -join ',')  → 幂等退出（不重复启动）"
        Write-Host "[start_deck] OK http://127.0.0.1:$Port/ 200"
        exit 0
    }
    if (-not $Force) {
        Write-Host "[start_deck] 失败：端口 $Port 被 PID=$($have -join ',') 占用，但 GET / 无 200 响应。" -ForegroundColor Red
        Write-Host "[start_deck] 处理：先跑 deck\stop_deck.ps1，或用 -Force 由本脚本清理后重启。" -ForegroundColor Red
        exit 2
    }
    Write-Host "[start_deck] -Force：清理不健康占位进程 PID=$($have -join ',')"
    foreach ($p in $have) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 20 -and (Get-ListenerPid -P $Port).Count -gt 0; $i++) { Start-Sleep -Milliseconds 500 }
    if ((Get-ListenerPid -P $Port).Count -gt 0) {
        Write-Host "[start_deck] 失败：清理后端口 $Port 仍被占用。" -ForegroundColor Red
        exit 3
    }
}

# ── ② 启动前检查（失败要"明确错误 + 非零退出"） ────────────────────────────────
$useLauncher = Test-Path -LiteralPath $Launcher
if (-not $useLauncher -and -not (Test-Path -LiteralPath $Py)) {
    Write-Host "[start_deck] 失败：既没有启动器 $Launcher，也没有仓库 Python $Py" -ForegroundColor Red
    exit 4
}

# ── ③ 分离启动（★核心：让新进程**不在**调用方的作业对象/进程树里） ─────────────
if ($Mechanism -eq 'wmi') {
    $cmd = if ($useLauncher) { "cmd.exe /c `"$Launcher`"" } else { "`"$Py`" -u `"$Server`"" }
    try {
        $newPid = Start-DetachedWmi -CmdLine $cmd -WorkDir $Repo
        Write-Host "[start_deck] WMI 分离启动：$cmd  （WmiPrvSE 创建，PID=$newPid，ShowWindow=0 隐藏控制台）"
    } catch {
        Write-Host "[start_deck] WMI 启动失败：$($_.Exception.Message) → 回退 Start-Process（仅扛正常退出，不扛作业强杀）" -ForegroundColor Yellow
        $Mechanism = 'startprocess'
    }
}
if ($Mechanism -eq 'startprocess') {
    if ($useLauncher) {
        $env:LWQUANT_CACHE_DIR = Join-Path $Repo 'data'   # 与仓外启动器保持一致（不依赖继承）
        $env:NO_PROXY = '*'; $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
        Write-Host "[start_deck] Start-Process 启动：cmd.exe /c `"$Launcher`" -WindowStyle Hidden"
        Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $Launcher -WindowStyle Hidden | Out-Null
    } else {
        $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
        Write-Host "[start_deck] Start-Process 启动：`"$Py`" -u `"$Server`" -WindowStyle Hidden"
        Start-Process -FilePath $Py -ArgumentList '-u', $Server -WorkingDirectory $Repo -WindowStyle Hidden | Out-Null
    }
}

# ── ④ 等就绪：端口在听 **且** GET / 200（最多 WaitSec 秒） ────────────────────
$deadline = (Get-Date).AddSeconds($WaitSec)
$ready = $false
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 700
    if ((Get-ListenerPid -P $Port).Count -gt 0 -and (Test-HttpOk -P $Port)) { $ready = $true; break }
}
$pids = Get-ListenerPid -P $Port
if (-not $ready) {
    Write-Host "[start_deck] 失败：$WaitSec 秒内未就绪（端口监听=$($pids.Count -gt 0)）。" -ForegroundColor Red
    if (Test-Path -LiteralPath $LogFile) {
        Write-Host "[start_deck] --- $LogFile 尾部 ---" -ForegroundColor Red
        Get-Content -LiteralPath $LogFile -Tail 12 | ForEach-Object { Write-Host "    $_" }
    }
    exit 5
}

Write-Host "[start_deck] 启动成功 PID=$($pids -join ',')  监听 127.0.0.1:$Port"
foreach ($path in @('/', '/control')) {
    $ok = Test-HttpOk -P $Port -Path $path
    Write-Host ("[start_deck] GET {0} -> {1}" -f $path, $(if ($ok) { '200' } else { '非200' }))
    if (-not $ok) { exit 5 }
}
exit 0

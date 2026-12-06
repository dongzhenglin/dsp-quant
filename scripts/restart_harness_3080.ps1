# restart_harness_3080.ps1
# Restart the DSHQuant bundled DeepSeek HARNESS service on 127.0.0.1:3080.
# Scope: SERVICE MANAGEMENT ONLY (stop/start the 3080 service + read-only probes/log reads).
#        It never edits code or configuration.
#
# PID detection order: Get-NetTCPConnection -> netstat -> web-gui.log "harness starting" + node StartTime.
# Post-restart verification (2026-10-05): bridge probes **+ GUI-level check** (scripts/check_harness_gui.py,
#   read-only). "port listening + /quant/agents 200" cannot prove the page renders: if the on-disk runtime
#   was upgraded without restarting, the shell is new while the plugin graph is old => blank page.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\restart_harness_3080.ps1 [-DelaySeconds 20] [-SkipGuiCheck]
param(
  [string]$Harness  = '',   # 缺省＝本脚本上一级的 harness/（不写死绝对路径）
  [string]$NodeExe  = 'C:\Users\Administrator\AppData\Local\Programs\DSH Desktop\resources\app.asar.unpacked\node_modules\node\bin\node.exe',
  [string]$KernelMode = '',    # 2026-11-21: desktop | bundled (empty = auto)
  [string]$KernelBin  = '',    # CLI lib/bin.js (desktop: inside app.asar)
  [string]$KernelExe  = '',    # desktop: DeepSeek Harness.exe; bundled: node.exe
  [string]$KernelVersion = '', # human-readable version for logs
  [int]$DelaySeconds      = 20,
  [int]$WaitSeconds       = 90,
  [int]$StartWaitSeconds  = 75,
  [switch]$SkipGuiCheck
)

if (-not $Harness) { $Harness = Join-Path (Split-Path -Parent $PSScriptRoot) 'harness' }

$ErrorActionPreference = 'SilentlyContinue'
$logPath = Join-Path $Harness 'home\restart-3080.log'
$guiLog  = Join-Path $Harness 'home\web-gui.log'
$outLog  = Join-Path $Harness 'home\restart-3080-node.out.log'
$errLog  = Join-Path $Harness 'home\restart-3080-node.err.log'
$bin     = Join-Path $Harness 'node_modules\@deepseek-ai\dsh\lib\bin.js'
$pkgJson = Join-Path $Harness 'node_modules\@deepseek-ai\dsh\package.json'

# 2026-11-18 R369: the default NodeExe points at a different user's DSH Desktop
# (Administrator) and does not exist on this machine => restart "succeeded" in logs
# while no process was launched ("no 3080 process could be identified" then exit).
# Resolve a real node in order: repo bundled runtime, then PATH. Never launch a ghost.
if (-not (Test-Path $NodeExe)) {
  $repoRoot = Split-Path -Parent $Harness
  foreach ($c in @(
      (Join-Path $repoRoot 'runtime\node\node.exe'),
      (Join-Path $Harness 'runtime\node\node.exe'),
      'D:\deepseekharness\resources\runtime\primary-runtime\node\node.exe')) {
    if (Test-Path $c) { $NodeExe = $c; break }
  }
}
if (-not (Test-Path $NodeExe)) {
  $n = Get-Command node -ErrorAction SilentlyContinue
  if ($n) { $NodeExe = $n.Source }
}
if (-not (Test-Path $NodeExe)) {
  Write-Log 'node executable not found (repo runtime + PATH); will try desktop kernel'
  $NodeExe = ''
}
Write-Log ("node = {0}" -f $(if ($NodeExe) { $NodeExe } else { '(none)' }))

function Write-Log([string]$msg) {
  $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
  Add-Content -Path $logPath -Value $line -Encoding UTF8
}

# 2026-11-21 kernel unification: prefer the desktop app.asar kernel (same engine
# as the desktop system, auto-follows its updates). Fall back to the bundled copy.
# ensure_harness.py passes the resolved values; manual runs resolve here.
if ((-not $KernelBin) -or (-not $KernelExe)) {
  $pyKernel = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'
  $kernelPy = Join-Path $PSScriptRoot 'harness_kernel.py'
  if ((Test-Path $pyKernel) -and (Test-Path $kernelPy)) {
    try {
      $kiJson = (& $pyKernel -X utf8 $kernelPy --json 2>$null | Out-String)
      if ($kiJson.Trim()) {
        $ki = $kiJson | ConvertFrom-Json
        if (-not $KernelMode)    { $KernelMode = [string]$ki.mode }
        if (-not $KernelBin)     { $KernelBin = [string]$ki.bin }
        if (-not $KernelExe)     { $KernelExe = [string]$ki.exe }
        if (-not $KernelVersion) { $KernelVersion = [string]$ki.version }
      }
    } catch { Write-Log ("kernel resolve failed: " + $_.Exception.Message) }
  }
}
if (-not $KernelBin)  { $KernelBin = $bin }
if (-not $KernelExe)  { $KernelExe = $NodeExe }
if (-not $KernelMode) { $KernelMode = 'bundled' }
if ((-not $KernelExe) -or (-not (Test-Path $KernelExe))) {
  Write-Log 'no kernel executable (desktop app.asar and bundled node both unavailable); abort restart'
  exit 2
}
Write-Log ("kernel = {0} {1} ({2})" -f $KernelMode, $KernelVersion, $KernelExe)

function Get-RuntimeVersion {
  if ($KernelVersion) { return $KernelVersion }
  if (Test-Path $pkgJson) {
    $m = Select-String -Path $pkgJson -Pattern '"version"\s*:\s*"([^"]+)"'
    if ($m -and $m.Matches.Count -gt 0) { return $m.Matches[0].Groups[1].Value }
  }
  return 'unknown'
}

function Test-HarnessUp {
  try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:3080/quant/agents' -TimeoutSec 6 -UseBasicParsing
    return ($r.StatusCode -eq 200)
  } catch { return $false }
}

function Get-PidByPort {
  # 1) authoritative: deck status API exposes the running HARNESS pid
  try {
    $j = (Invoke-WebRequest -Uri 'http://localhost:8787/api/harness' -TimeoutSec 8 -UseBasicParsing).Content | ConvertFrom-Json
    $rp = 0
    try { $rp = [int]$j.harness.running_pid } catch {}
    if ($rp -gt 0) { return $rp }
  } catch {}
  try {
    $c = Get-NetTCPConnection -State Listen -LocalPort 3080 -ErrorAction Stop
    if ($c) { return [int](@($c)[0].OwningProcess) }
  } catch {}
  $hit = @(netstat -ano | Select-String -Pattern '127\.0\.0\.1:3080\s+\S+\s+LISTENING\s+(\d+)')
  if ($hit.Count -gt 0) { return [int]$hit[0].Matches[0].Groups[1].Value }
  return 0
}

# last "[<weekday> yyyy/MM/dd HH:mm:ss.ff] harness starting" stamp -> first node started right after it
function Get-PidByLog {
  if (-not (Test-Path $guiLog)) { return 0 }
  $pat = '(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2})[^\]]*\]\s*harness starting'
  $stamp = $null
  foreach ($l in @(Get-Content $guiLog -Encoding UTF8)) {
    $m = [regex]::Match([string]$l, $pat)
    if ($m.Success) {
      try {
        $stamp = New-Object datetime([int]$m.Groups[1].Value, [int]$m.Groups[2].Value, [int]$m.Groups[3].Value,
                                     [int]$m.Groups[4].Value, [int]$m.Groups[5].Value, [int]$m.Groups[6].Value)
      } catch {}
    }
  }
  if (-not $stamp) { return 0 }
  $cand = @()
  foreach ($p in @(Get-Process -Name node,'DeepSeek Harness' -ErrorAction SilentlyContinue)) {
    try { if ($p.StartTime -ge $stamp.AddSeconds(-2)) { $cand += $p } } catch {}
  }
  if ($cand.Count -gt 0) { return [int](@($cand | Sort-Object StartTime)[0].Id) }
  return 0
}

function Get-TokenUrl {
  # 2026-10-05 fix: the old implementation returned the LAST token found in web-gui.log, but a manual
  #   restart writes its fresh token to restart-3080-node.out.log => the logged GUI url was the PREVIOUS
  #   startup's token (opening it = 401 blank page). Now every candidate from both logs is probed,
  #   newest file first / newest line first, and only a URL that really answers 200 is returned.
  $pat = 'http://127\.0\.0\.1:3080/\?token=\S+'
  $cands = @()
  foreach ($f in @($guiLog, $outLog)) {
    if (-not (Test-Path $f)) { continue }
    try { $mt = (Get-Item $f).LastWriteTime } catch { $mt = [datetime]'1970-01-01' }
    $hits = @(Get-Content $f -Encoding UTF8 | Select-String -Pattern $pat)
    for ($i = $hits.Count - 1; $i -ge 0; $i--) {
      $cands += [pscustomobject]@{ mt = $mt; ord = $i; url = ([string]$hits[$i].Line).Trim() }
    }
  }
  foreach ($c in @($cands | Sort-Object mt, ord -Descending)) {
    try {
      $r = Invoke-WebRequest -Uri $c.url -TimeoutSec 8 -UseBasicParsing
      if ($r.StatusCode -eq 200) { return $c.url }
    } catch {}
  }
  if ($cands.Count -gt 0) { return (@($cands | Sort-Object mt, ord -Descending)[0]).url }
  return ''
}

# 2026-10-05: a restart must be verified at the GUI level, not only by "port listening + /quant/agents 200".
#   When the on-disk runtime was upgraded without restarting, the shell is new while the in-memory plugin
#   graph is old => /plugins/**/client.js is not served and the whole page stays blank, while both old
#   probes still answer 200. This calls the read-only checker scripts/check_harness_gui.py.
#   NOTE: keep this file ASCII-only - it is launched by Windows PowerShell 5.1, which reads BOM-less
#   files as ANSI (non-ASCII literals would be mojibake and can break parsing).
function Invoke-GuiCheck {
  $root = Split-Path $Harness -Parent
  $py  = Join-Path $root '.venv\Scripts\python.exe'
  $chk = Join-Path $root 'scripts\check_harness_gui.py'
  if (-not (Test-Path $py))  { Write-Log 'GUI check skipped: repo .venv python not found'; return }
  if (-not (Test-Path $chk)) { Write-Log 'GUI check skipped: scripts/check_harness_gui.py not found'; return }
  try {
    # console capture: keep the checker's UTF-8 Chinese readable in the log (PS5 decodes native
    # output with [Console]::OutputEncoding, whose default here is the ANSI code page => mojibake)
    $prevEnc = [Console]::OutputEncoding
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
    $outTxt = (& $py -X utf8 $chk 2>&1 | Out-String)
    $code = $LASTEXITCODE
    try { [Console]::OutputEncoding = $prevEnc } catch {}
    foreach ($ln in ($outTxt -split "`r?`n")) { if ($ln.Trim()) { Write-Log ("gui " + $ln.Trim()) } }
    if ($code -eq 0) { Write-Log 'GUI check = PASS (shell/assets/client bundles/bridge all 200)' }
    else { Write-Log ("GUI check = FAIL (exit={0}) - the full GUI may be blank; see lines above" -f $code) }
  } catch { Write-Log ("GUI check error: " + $_.Exception.Message) }
}

$ver = Get-RuntimeVersion
Write-Log ("restart requested; runtime on disk = {0}; delay = {1}s" -f $ver, $DelaySeconds)

if ($DelaySeconds -gt 0) { Start-Sleep -Seconds $DelaySeconds }

# 1) locate and stop the current 3080 service
$oldPid = Get-PidByPort
$how = 'port'
if ($oldPid -eq 0) { $oldPid = Get-PidByLog; $how = 'log+starttime' }
if ($oldPid -ne 0) {
  Write-Log ("stopping 3080 service: pid = {0} (detected by {1})" -f $oldPid, $how)
  Stop-Process -Id $oldPid -Force
  Start-Sleep -Seconds 2
  $still = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
  if ($still) {
    Write-Log ("Stop-Process left pid {0} alive; trying taskkill /T /F" -f $oldPid)
    & taskkill /PID $oldPid /T /F 2>&1 | Out-Null
    Start-Sleep -Seconds 2
    $still = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
  }
  if ($still) { Write-Log ("stop FAILED - pid {0} is still alive (sandbox/ACL denial?)" -f $oldPid) }
  else { Write-Log ("pid {0} stopped" -f $oldPid) }
} else {
  Write-Log 'no 3080 process could be identified (port probe and log heuristic both failed)'
}

# 2) let the supervised loop bring it back
$newUp = $false
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 3
  if (Test-HarnessUp) { $newUp = $true; Write-Log 'service came back (supervised loop)'; break }
}

# 3) otherwise start it from the canonical runtime ourselves
if (-not $newUp) {
  Write-Log ("supervised restart not detected; starting kernel mode={0} version={1}" -f $KernelMode, $KernelVersion)
  Write-Log ("  exe={0}" -f $KernelExe)
  Write-Log ("  bin={0}" -f $KernelBin)
  $env:DSH_HOME = Join-Path $Harness 'home'
  $env:ELECTRON_RUN_AS_NODE = '1'
  $env:DSQ_HARNESS_KERNEL_MODE = $KernelMode
  $env:DSQ_HARNESS_KERNEL_VERSION = $KernelVersion
  $argLine = '"{0}" web --no-open --host 127.0.0.1' -f $KernelBin
  Start-Process -FilePath $KernelExe -ArgumentList $argLine -WorkingDirectory $Harness `
                -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog
  $deadline2 = (Get-Date).AddSeconds($StartWaitSeconds)
  while ((Get-Date) -lt $deadline2) {
    Start-Sleep -Seconds 3
    if (Test-HarnessUp) { $newUp = $true; break }
  }
}

# 4) read-only verification
if ($newUp) {
  Write-Log ("service is UP (runtime on disk = {0})" -f $ver)
  foreach ($path in @('/quant/agents', '/quant/niu/sessions')) {
    try {
      $r = Invoke-WebRequest -Uri ('http://127.0.0.1:3080' + $path) -TimeoutSec 15 -UseBasicParsing
      Write-Log ("probe {0} -> HTTP {1}" -f $path, $r.StatusCode)
    } catch {
      Write-Log ("probe {0} -> ERR {1}" -f $path, $_.Exception.Message)
    }
  }
  $tok = Get-TokenUrl
  if ($tok) { Write-Log ("GUI url: {0}" -f $tok) }
  if (Test-Path $errLog) {
    $e = Get-Content $errLog -Tail 5 -Encoding UTF8
    if ($e) { Write-Log ("stderr tail: " + ($e -join ' | ')) }
  }
  # 2026-10-05: GUI-level verification (port listening + bridge 200 alone cannot prove the page renders)
  if (-not $SkipGuiCheck) { Invoke-GuiCheck }
} else {
  Write-Log 'service FAILED to come up within the wait window - check web-gui.log / restart-3080-node.err.log'
}
Write-Log 'restart sequence finished'

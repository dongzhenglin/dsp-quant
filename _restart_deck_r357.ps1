# R357 (2026-10-20): restart the Deck so the running process picks up the new
# config/tasks.yaml (data/sched_tasks caches the parsed list per process) and the
# edited deck/live_api.py. ASCII-ONLY; $PSScriptRoot avoids a literal CJK path.
# NOTE: never name a variable $pid -- it is a read-only automatic variable, and
# assigning to it makes the whole loop body silently do nothing (measured here:
# the first version of this script printed "listeners -> 948" and then killed
# nothing, because the foreach variable was $pid).
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log  = Join-Path $root 'logs\restart_deck_r357.log'
$lines = New-Object System.Collections.Generic.List[string]
function Say([string]$s) { $lines.Add($s); Write-Host $s }

Say ("==== R357 deck restart {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))

$owning = @()
try { $owning = (Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction Stop | Select-Object -ExpandProperty OwningProcess) } catch { Say ("  net tcp query failed: " + $_.Exception.Message) }
$owning = @($owning | Sort-Object -Unique)
Say ("  listeners on :8787 -> " + (($owning | ForEach-Object { "$_" }) -join ', '))

foreach ($procId in $owning) {
    try {
        $proc = Get-Process -Id $procId -ErrorAction Stop
        Say ("  killing pid {0} ({1}, started {2})" -f $procId, $proc.ProcessName, $proc.StartTime)
        Stop-Process -Id $procId -Force -ErrorAction Stop
        Say ("  killed pid {0}" -f $procId)
    } catch { Say ("  kill pid {0} failed: {1}" -f $procId, $_.Exception.Message) }
}
Start-Sleep -Seconds 3
$still = @()
try { $still = @(Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess) } catch { }
Say ("  listeners after kill -> " + (($still | ForEach-Object { "$_" }) -join ', '))

# let the project's own watchdog start it (same code path as LWQuant-DeckGuard)
$py = Join-Path $root '.venv\Scripts\python.exe'
try {
    & $py -X utf8 (Join-Path $root 'deck\ensure_deck.py') 2>&1 | ForEach-Object { Say ("  " + $_) }
} catch { Say ("  ensure_deck failed: " + $_.Exception.Message) }

# verify: the API must now report the NEW schedule strings (yaml re-read)
$okNew = $false
for ($i = 0; $i -lt 6; $i++) {
    Start-Sleep -Seconds 3
    try {
        $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8787/api/live/task_console' -TimeoutSec 20
        if (-not $r.ok) { continue }
        $want = [ordered]@{ 'LWQuant-TushareInc' = '19:05'; 'LWQuant-DailyPipeline' = '20:05';
                            'LWQuant-EtfMap' = '20:35'; 'LWQuant-FactorPoolPublish' = '21:50';
                            'LWQuant-LakeMatrix' = '22:05' }
        $bad = 0
        foreach ($n in $want.Keys) {
            $row = @($r.rows | Where-Object { $_.name -eq $n })
            if ($row.Count -lt 1) { $bad++; Say ("  {0}: row missing" -f $n); continue }
            $hit = ($row[0].schedule -match [regex]::Escape($want[$n]))
            Say ("  {0,-30} schedule='{1}' next='{2}' expect={3} => {4}" -f $n, $row[0].schedule, $row[0].next_ts, $want[$n], $(if ($hit) { 'OK' } else { 'MISMATCH' }))
            if (-not $hit) { $bad++ }
        }
        $okNew = ($bad -eq 0)
        if ($okNew) { break }
    } catch { Say ("  api not ready: " + $_.Exception.Message) }
}
Say ("  RESULT: schedule column refreshed = {0}" -f $okNew)

# the portal semantic line must now quote the pipeline time from config
try {
    $d = Invoke-RestMethod -Uri 'http://127.0.0.1:8787/api/live/portal_dash' -TimeoutSec 40
    Say ("  data_semantic = {0}" -f $d.data_semantic)
} catch { Say ("  portal_dash query failed: " + $_.Exception.Message) }

Say ("==== done {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Set-Content -LiteralPath $log -Value $lines -Encoding UTF8

# R357 (2026-10-20): retime the evening chain to after 19:00.
# ASCII-ONLY ON PURPOSE. No literal repo path: $PSScriptRoot is used because
# the checkout path contains CJK. The script only rewrites the TRIGGER of the
# listed tasks (Set-ScheduledTask -Trigger); it does not delete/recreate them,
# so Last Run Time/Result, StartWhenAvailable and the actions stay as they are.
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log  = Join-Path $root 'logs\apply_r357_schtasks.log'
if (-not (Test-Path (Join-Path $root 'logs'))) { New-Item -ItemType Directory -Path (Join-Path $root 'logs') | Out-Null }
$lines = New-Object System.Collections.Generic.List[string]
function Say([string]$s) { $lines.Add($s); Write-Host $s }

Say ("==== R357 apply (Set-ScheduledTask) start {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))

$map = [ordered]@{
  'LWQuant-TushareInc'             = '19:05'
  'LWQuant-AfterCloseScan'         = '19:10'
  'LWQuant-FactorArchive'          = '19:15'
  'LWQuant-AuctionSignal'          = '19:20'
  'LWQuant-AdataHotRank'           = '19:40'
  'LWQuant-AdataNorthFlow'         = '19:41'
  'LWQuant-IndexValuation'         = '19:45'
  'LWQuant-WufuCache'              = '19:50'
  'LWQuant-MinuteBackfill'         = '19:55'
  'LWQuant-DailyPipeline'          = '20:05'
  'LWQuant-TickCollect'            = '20:15'
  'LWQuant-PositionRisk'           = '20:20'
  'LWQuant-EtfMap'                 = '20:35'
  'LWQuant-FactorDaily'            = '20:50'
  'LWQuant-FactorLifecycle'        = '21:05'
  'LWQuant-CrowdingCache'          = '21:20'
  'LWQuant-BreadthSentimentCache'  = '21:21'
  'LWQuant-FactorPoolPublish'      = '21:50'
  'LWQuant-FactorCorr'             = '21:55'
  'LWQuant-DimSnapshot'            = '22:00'
  'LWQuant-LakeMatrix'             = '22:05'
}

$today = (Get-Date -Format 'yyyy-MM-dd')
$ok = 0; $bad = @()
foreach ($name in $map.Keys) {
    $hhmm = $map[$name]
    try {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop
        $trg  = $task.Triggers
        if ($null -eq $trg -or $trg.Count -lt 1) { throw 'no trigger' }
        $trg[0].StartBoundary = ('{0}T{1}:00' -f $today, $hhmm)
        Set-ScheduledTask -TaskName $name -Trigger $trg -ErrorAction Stop | Out-Null
        $after = (Get-ScheduledTask -TaskName $name -ErrorAction Stop).Triggers[0].StartBoundary
        Say ("  OK   {0,-32} -> {1}   (trigger now {2})" -f $name, $hhmm, $after)
        $ok++
    } catch {
        Say ("  FAIL {0,-32} -> {1}   {2}" -f $name, $hhmm, $_.Exception.Message)
        $bad += $name
    }
}

Say ("---- retimed {0} / {1}; failed: {2}" -f $ok, $map.Count, ($(if ($bad.Count) { $bad -join ', ' } else { 'none' })))

# Independent read-back straight from the task XML files (does not trust the API).
Say '---- read-back from C:\Windows\System32\Tasks\LWQuant-* ----'
foreach ($name in $map.Keys) {
    $p = Join-Path 'C:\Windows\System32\Tasks' $name
    if (Test-Path $p) {
        try {
            $x = Get-Content -LiteralPath $p -Raw -Encoding Unicode
            $m = [regex]::Match($x, '<StartBoundary>([^<]+)</StartBoundary>')
            $swa = [regex]::Match($x, '<StartWhenAvailable>([^<]+)</StartWhenAvailable>')
            Say ("  {0,-32} start={1}  swa={2}" -f $name, $(if ($m.Success) { $m.Groups[1].Value } else { '?' }), $(if ($swa.Success) { $swa.Groups[1].Value } else { '?' }))
        } catch { Say ("  {0,-32} xml read failed: {1}" -f $name, $_.Exception.Message) }
    } else { Say ("  {0,-32} xml MISSING" -f $name) }
}

# Status of the registry (install_tasks --status prints its own report).
Say '---- install_tasks.py --status ----'
try {
    $py = Join-Path $root '.venv\Scripts\python.exe'
    & $py -X utf8 (Join-Path $root 'scripts\install_tasks.py') --status 2>&1 | ForEach-Object { Say ("  " + $_) }
} catch { Say ("  status failed: " + $_.Exception.Message) }

Say ("==== R357 apply done {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Set-Content -LiteralPath $log -Value $lines -Encoding UTF8

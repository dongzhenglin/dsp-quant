# R357 (2026-10-20) final pass: (1) remove the config/ backups the T1 guard forbids,
# (2) run the guard set that needs an unconfined/elevated context (Task Scheduler +
# config/ write). ASCII-ONLY; $PSScriptRoot avoids a literal CJK path.
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log  = Join-Path $root 'logs\guards_r357.log'
$lines = New-Object System.Collections.Generic.List[string]
function Say([string]$s) { $lines.Add($s); Write-Host $s }

Say ("==== R357 final pass {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))

Say '---- [1] cleanup: config backups (T1 guard forbids .bak under config/) ----'
foreach ($f in @('config\tasks.yaml.bak-r357', 'config\tasks.yaml.example.bak-r357', 'config\_probe_write.txt')) {
    $p = Join-Path $root $f
    if (Test-Path -LiteralPath $p) {
        try { Remove-Item -LiteralPath $p -Force -ErrorAction Stop; Say ("  removed  " + $f) }
        catch { Say ("  FAILED   " + $f + " : " + $_.Exception.Message) }
    } else { Say ("  absent   " + $f) }
}
$left = @(Get-ChildItem -LiteralPath (Join-Path $root 'config') -Filter '*.bak*' -ErrorAction SilentlyContinue)
Say ("  config/*.bak* remaining = " + $left.Count)

Say '---- [2] guards (elevated / unconfined) ----'
$py = Join-Path $root '.venv\Scripts\python.exe'
$guards = @('test_docs_index.py', 'test_page_route_inventory.py', 'test_task_registry_parity.py',
            'test_sched_canonical.py', 'test_sched_truthfulness.py', 'test_task_console_config.py',
            'test_chain_step_parity.py')
foreach ($g in $guards) {
    $out = & $py -B -X utf8 (Join-Path $root ('validation\' + $g)) 2>&1
    $rc = $LASTEXITCODE
    $tail = @($out | Select-Object -Last 3)
    Say ("  {0,-34} rc={1}   {2}" -f $g, $rc, (($tail | ForEach-Object { "$_" }) -join ' | '))
    foreach ($ln in $out) { Say ("      " + $ln) }
}

Say ("==== done {0} ====" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Set-Content -LiteralPath $log -Value $lines -Encoding UTF8

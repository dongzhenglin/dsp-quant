# ============================================================
#  _fix_stop_on_idle.ps1  (2026-11-25, R623)
#
#  WHY
#  ----
#  ALL 35 LWQuant scheduled tasks currently carry
#      <StopOnIdleEnd>true</StopOnIdleEnd>
#  inside <IdleSettings>.  That means: as soon as the machine
#  stops being "idle" (i.e. somebody touches keyboard/mouse, or a
#  foreground process starts), Windows TERMINATES the running task.
#
#  Evidence (2026-11-25):
#    LWQuant-DailyPipeline started 20:05:02, was killed at 21:25:44
#    after 1h20m42s with  rc=1  and  no error / no traceback,
#    while the operator was actively running commands.
#    Same signature as the Deck deaths (rc=4294967295) and the
#    intermittent task failures logged across many nights.
#
#  WHAT THIS DOES
#  --------------
#  Set StopOnIdleEnd = $false for every LWQuant-* task.
#  It does NOT touch triggers, actions, principals or credentials.
#
#  MUST run elevated.  Log -> logs/fix_stop_on_idle.log
# ============================================================
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'fix_stop_on_idle.log'

function W($m) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $m"
    $line | Out-File -FilePath $log -Encoding utf8 -Append
}

W "=== start fix_stop_on_idle ==="

$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -like 'LWQuant-*' }
W ("found " + @($tasks).Count + " LWQuant tasks")

$ok = 0; $fail = 0
foreach ($t in $tasks) {
    $s = $t.Settings
    if ($s.StopOnIdleEnd -ne $true) {
        W ("skip   " + $t.TaskName + "  (already false)")
        continue
    }
    try {
        $s.StopOnIdleEnd = $false
        Set-ScheduledTask -TaskName $t.TaskName -Settings $s -ErrorAction Stop | Out-Null
        $ok++
        W ("fixed  " + $t.TaskName)
    } catch {
        $fail++
        W ("FAILED " + $t.TaskName + " : " + $_.Exception.Message)
    }
}

W ("done: fixed=" + $ok + " failed=" + $fail)

$still = Get-ScheduledTask | Where-Object { $_.TaskName -like 'LWQuant-*' -and $_.Settings.StopOnIdleEnd -eq $true }
W ("remaining StopOnIdleEnd=true : " + @($still).Count)

W "=== end ==="
exit 0

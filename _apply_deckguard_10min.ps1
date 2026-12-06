# ============================================================
#  Apply-DeckGuard-10Min.ps1  (2026-11-24, R543)
#
#  Lowers the LWQuant-DeckGuard repetition interval from 30 min to 10 min,
#  so a Deck crash leaves the portal dead for <=10 min instead of <=30.
#
#  HISTORY / WHY NOT schtasks:
#   * schtasks /Change        -> "ERROR: Access is denied." (needs elevation)
#   * schtasks /Change /RI 10 (elevated) -> HANGS on
#       "Please enter the run as password for ..."
#     because that task's principal carries a stored credential.
#   => Use Set-ScheduledTask, which preserves the existing principal and
#      therefore never asks for a password.
#
#  Also keeps config/tasks.yaml in sync (test_task_registry_parity compares
#  yaml against schtasks; changing only one side turns that guard red).
#
#  RUN ELEVATED. Verify:
#    schtasks /Query /TN "LWQuant-DeckGuard" /XML | findstr Interval
# ============================================================
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Start-Transcript -Path (Join-Path $logDir 'apply_deckguard_10min.log') -Append -Force | Out-Null

$TASK = 'LWQuant-DeckGuard'

Write-Host "[1/3] Set-ScheduledTask -> PT10M ..."
try {
    $t = Get-ScheduledTask -TaskName $TASK -ErrorAction Stop
    $trig = $t.Triggers
    $n = 0
    foreach ($x in $trig) {
        try { $x.Repetition.Interval = 'PT10M'; $n++ } catch { }
    }
    Set-ScheduledTask -TaskName $TASK -Trigger $trig -ErrorAction Stop | Out-Null
    Write-Host ("  OK: triggers updated = " + $n)
} catch {
    Write-Host ("  FAILED: " + $_.Exception.Message) -ForegroundColor Red
    Stop-Transcript | Out-Null
    exit 1
}

Write-Host "[2/3] sync config/tasks.yaml ..."
$yaml = Join-Path $root 'config\tasks.yaml'
if (Test-Path $yaml) {
    $txt = Get-Content $yaml -Raw -Encoding UTF8
    $before = $txt
    $txt = $txt -replace 'every_minutes:\s*30', 'every_minutes: 10'
    $txt = $txt -replace '\u6bcf 30min \u5b88\u62a4', '\u6bcf 10min \u5b88\u62a4'
    if ($txt -ne $before) {
        [System.IO.File]::WriteAllText($yaml, $txt, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "  yaml updated"
    } else {
        Write-Host "  yaml unchanged (pattern not found - check manually)"
    }
} else {
    Write-Host "  yaml not found" -ForegroundColor Yellow
}

Write-Host "[3/3] verify ..."
$after = Get-ScheduledTask -TaskName $TASK
foreach ($x in $after.Triggers) {
    Write-Host ("  Interval=" + $x.Repetition.Interval + " Duration=" + $x.Repetition.Duration)
}
& (Join-Path $root '.venv\Scripts\python.exe') -B -X utf8 (Join-Path $root 'validation\test_task_registry_parity.py')
Write-Host ("  registry_parity rc=" + $LASTEXITCODE)

Stop-Transcript | Out-Null
exit 0

# Companion fix for _apply_deckguard_10min.ps1 (2026-11-24, R543).
# The task XML carried <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>.
# With the repetition interval now also PT10M, a guard run that takes ~10 min
# would be killed exactly when the next one starts. Raise the limit to PT30M.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Add-Content -Path (Join-Path $logDir 'apply_deckguard_10min.log') -Value ("[fix-etl] start " + (Get-Date -Format 'HH:mm:ss')) -Encoding UTF8
try {
    $t = Get-ScheduledTask -TaskName 'LWQuant-DeckGuard' -ErrorAction Stop
    $s = $t.Settings
    $s.ExecutionTimeLimit = 'PT30M'
    Set-ScheduledTask -TaskName 'LWQuant-DeckGuard' -Settings $s -ErrorAction Stop | Out-Null
    $v = (Get-ScheduledTask -TaskName 'LWQuant-DeckGuard').Settings.ExecutionTimeLimit
    Add-Content -Path (Join-Path $logDir 'apply_deckguard_10min.log') -Value ("[fix-etl] OK ExecutionTimeLimit=" + $v) -Encoding UTF8
} catch {
    Add-Content -Path (Join-Path $logDir 'apply_deckguard_10min.log') -Value ("[fix-etl] FAILED: " + $_.Exception.Message) -Encoding UTF8
    exit 1
}
exit 0

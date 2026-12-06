# ============================================================
#  _apply_task_settings.ps1  (2026-11-24, R568)
#
#  Runs:  python scripts/install_tasks.py --apply-settings
#  which only corrects the power / catch-up policy (StartWhenAvailable
#  = "run as soon as possible after a missed start") and does NOT
#  rebuild or delete any task.
#
#  Why: LWQuant-AstockValuation / -StockBasic / -Moneyflow all showed
#  result = -2147020576 (0x800710E0, start refused) or 7 (network) and
#  none of them had StartWhenAvailable set, so a refused start costs a
#  whole day of data.
#
#  MUST run elevated. Output goes to logs/apply_settings.log.
# ============================================================
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'apply_settings.log'
$py = Join-Path $root '.venv\Scripts\python.exe'
$script = Join-Path $root 'scripts\install_tasks.py'

"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] start apply-settings" | Out-File -FilePath $log -Encoding utf8
& $py -B -X utf8 $script --apply-settings *>> $log
"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] exit=$LASTEXITCODE" | Out-File -FilePath $log -Encoding utf8 -Append
exit 0

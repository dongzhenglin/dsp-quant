$ErrorActionPreference = 'Continue'
$logDir = 'D:\DEEPSEEK\DSHQuant\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'fix_stop_on_idle_v3.log'
function W($m) {
    $line = "[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $m
    $line | Out-File -FilePath $log -Encoding utf8 -Append
}
function IsTrue($name) {
    $x = (schtasks /Query /TN $name /XML 2>$null) -join " "
    return ($x -match '<StopOnIdleEnd>true</StopOnIdleEnd>')
}
W "=== start v3 (IdleSettings.StopOnIdleEnd) ==="
$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -like 'LWQuant-*' }
W ("found " + @($tasks).Count + " tasks")
$ok = 0
$fail = 0
foreach ($t in $tasks) {
    $n = $t.TaskName
    $before = IsTrue $n
    try {
        $s = $t.Settings
        $s.IdleSettings.StopOnIdleEnd = $false
        Set-ScheduledTask -TaskName $n -Settings $s -ErrorAction Stop | Out-Null
        $after = IsTrue $n
        if ($after) {
            $fail = $fail + 1
            W ("FAIL " + $n + " : XML still true (before=" + $before + ")")
        } else {
            $ok = $ok + 1
            W ("OK   " + $n + " : " + $before + " -> false")
        }
    } catch {
        $fail = $fail + 1
        W ("FAIL " + $n + " : " + $_.Exception.Message)
    }
}
W ("done fixed=" + $ok + " failed=" + $fail)
$still = 0
foreach ($t in $tasks) { if (IsTrue $t.TaskName) { $still = $still + 1 } }
W ("verify remaining=true " + $still)
W "=== end ==="
exit 0

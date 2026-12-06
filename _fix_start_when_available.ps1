$ErrorActionPreference = 'Continue'
$logDir = 'D:\DEEPSEEK\DSHQuant\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'fix_start_when_available.log'
function W($m) {
    $line = "[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $m
    $line | Out-File -FilePath $log -Encoding utf8 -Append
}
function XHas($name, $tag) {
    $x = (schtasks /Query /TN $name /XML 2>$null) -join " "
    return ($x -match ("<" + $tag + ">true</" + $tag + ">"))
}
W "=== start StartWhenAvailable ==="
$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -like 'LWQuant-*' }
W ("found " + @($tasks).Count + " tasks")
$ok = 0
$fail = 0
foreach ($t in $tasks) {
    $n = $t.TaskName
    $before = XHas $n 'StartWhenAvailable'
    try {
        $s = $t.Settings
        $s.StartWhenAvailable = $true
        Set-ScheduledTask -TaskName $n -Settings $s -ErrorAction Stop | Out-Null
        $after = XHas $n 'StartWhenAvailable'
        if ($after) {
            $ok = $ok + 1
            W ("OK   " + $n + " : " + $before + " -> true")
        } else {
            $fail = $fail + 1
            W ("FAIL " + $n + " : XML still absent (before=" + $before + ")")
        }
    } catch {
        $fail = $fail + 1
        W ("FAIL " + $n + " : " + $_.Exception.Message)
    }
}
W ("done fixed=" + $ok + " failed=" + $fail)
$still = 0
foreach ($t in $tasks) { if (-not (XHas $t.TaskName 'StartWhenAvailable')) { $still = $still + 1 } }
W ("verify missing StartWhenAvailable " + $still)
# 顺带复核 StopOnIdleEnd 没被改回去
$idle = 0
foreach ($t in $tasks) { if (XHas $t.TaskName 'StopOnIdleEnd') { $idle = $idle + 1 } }
W ("recheck StopOnIdleEnd=true " + $idle)
W "=== end ==="
exit 0

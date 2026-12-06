# -*- coding: utf-8 -*-
"""R357 校验：每个 LWQuant-* 计划任务的 XML 里 Command+Arguments 指向的启动器**真实存在**。

为什么不用 `install_tasks.py --status` 的「路径失效」判定：那条判定依赖
`schtasks /Query /FO LIST /V` 的文本，而该输出在非控制台/提权会话里编码会漂
（本次实测：提权 PowerShell 里 python 打 UTF-8、控制台按 936 解码 ⇒ 路径变乱码 ⇒
31 条全被误报「路径失效」）。这里直接读任务 XML 的 `<Command>/<Arguments>`，绕开编码。
"""
import os
import re
import sys

TASKS = ['DeckGuard', 'BreakoutMon', 'TushareInc', 'IndexValuation', 'AfterCloseScan',
         'MinuteBackfill', 'WufuCache', 'TickCollect', 'AstockSync', 'Moneyflow',
         'StockBasic', 'SwIndustry', 'AuctionSignal', 'PositionRisk', 'FactorArchive',
         'DailyPipeline', 'DailyRetry', 'EtfMap', 'FactorDaily', 'FactorLifecycle',
         'FactorPoolPublish', 'CrowdingCache', 'BreadthSentimentCache', 'FactorCorr',
         'DimSnapshot', 'DevDriver', 'PlanMonitor', 'ChangesMon', 'AdataHotRank',
         'AdataNorthFlow', 'LakeMatrix']

bad, rows = [], []
for n in TASKS:
    p = os.path.join(r'C:\Windows\System32\Tasks', 'LWQuant-' + n)
    if not os.path.exists(p):
        bad.append((n, 'task xml missing'))
        continue
    x = open(p, encoding='utf-16', errors='replace').read()
    mc = re.search(r'<Command>([^<]+)</Command>', x)
    ma = re.search(r'<Arguments>([^<]+)</Arguments>', x)
    cmd = mc.group(1) if mc else ''
    arg = (ma.group(1) if ma else '').strip()
    # schtasks 把 /TR 的 .cmd 直接写进 <Command>，<Arguments> 通常为空
    if arg.startswith('"'):
        target = arg[1:arg.find('"', 1)] if arg.find('"', 1) > 0 else arg.strip('"')
    elif arg:
        target = arg.split(' ')[0]
    else:
        target = cmd
    ok = bool(target) and os.path.exists(target)
    rows.append((n, ok, target, cmd))
    if not ok:
        bad.append((n, (cmd + ' ' + arg)[:140]))

print('已核任务 %d ｜ 启动器存在 %d ｜ 路径失效 %d' % (len(rows), len(rows) - len(bad), len(bad)))
bad_targets = {b[0] for b in bad}
for n, ok, target, cmd in rows:
    if not ok:
        print('  XX  %-32s cmd=%r target=%r' % (n, cmd, target))
print('结论：' + ('全部启动器可解析 ✅' if not bad else '存在路径失效 ❌ ' + str(bad)))
sys.exit(1 if bad else 0)

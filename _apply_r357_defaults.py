# -*- coding: utf-8 -*-
"""R357 一次性脚本：把 data/sched_tasks.py::DEFAULT_TASKS 的时刻与 tasks.yaml 对齐（幂等）。

为什么用脚本而不是手改：该文件里 DEFAULT_TASKS 的中文有一部分是 \\uXXXX 转义字面量，
手抄容易把转义写坏；这里只动 **纯 ASCII 的时刻 token**（desc 前缀 + schedule.time），
其余字节一律不动，并打印逐条替换结果供核对。
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
P = BASE / "data" / "sched_tasks.py"

NEW = {
    "LWQuant-TushareInc": "19:05",
    "LWQuant-AfterCloseScan": "19:10",
    "LWQuant-MinuteBackfill": "19:55",
    "LWQuant-WufuCache": "19:50",
    "LWQuant-FactorArchive": "19:15",
    "LWQuant-DailyPipeline": "20:05",
    "LWQuant-FactorDaily": "20:50",
    "LWQuant-FactorPoolPublish": "21:50",
    "LWQuant-CrowdingCache": "21:20",
    "LWQuant-BreadthSentimentCache": "21:21",
    "LWQuant-FactorLifecycle": "21:05",
    "LWQuant-FactorCorr": "21:55",
}

src = P.read_text(encoding="utf-8")
start = src.index("DEFAULT_TASKS = [")
end = src.index("\n]\n", start) + 3
head, body, tail = src[:start], src[start:end], src[end:]

# 按 `{"name": "LWQuant-...` 切块，块内只替换第一处 desc 时刻与第一处 schedule 时刻
parts = re.split(r'(?=\{"name": "LWQuant-)', body)
out, report = [], []
for ch in parts:
    m = re.search(r'\{"name": "([^"]+)"', ch)
    if not m or m.group(1) not in NEW:
        out.append(ch)
        continue
    name, new = m.group(1), NEW[m.group(1)]
    old_times = []
    ch2, n1 = re.subn(r'("desc":\s*")(\d{2}:\d{2})', lambda mm: mm.group(1) + new, ch, count=1)
    ch2, n2 = re.subn(r'("time":\s*")(\d{2}:\d{2})', lambda mm: mm.group(1) + new, ch2, count=1)
    for mm in re.finditer(r'"desc":\s*"(\d{2}:\d{2})|"time":\s*"(\d{2}:\d{2})"', ch):
        old_times.append(mm.group(1) or mm.group(2))
    report.append((name, old_times, new, n1 + n2))
    out.append(ch2)

new_src = head + "".join(out) + tail
print("%-32s %-24s -> %s  (替换 %s 处)" % ("任务", "原时刻(desc/time)", "新时刻", "n"))
bad = []
for name, old, new, n in report:
    print("%-32s %-24s -> %s  (%d)" % (name, "/".join(old) or "-", new, n))
    if n != 2:
        bad.append(name)
if bad:
    print("❌ 替换处数不为 2 的任务（未写盘）：", bad)
    sys.exit(1)
P.write_text(new_src, encoding="utf-8", newline="")
print("\n✅ 已写入 %s（%d 字节 -> %d 字节）" % (P, len(src.encode()), len(new_src.encode())))

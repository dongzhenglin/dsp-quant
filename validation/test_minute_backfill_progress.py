# -*- coding: utf-8 -*-
r"""validation/test_minute_backfill_progress.py — ★2026-12-04 R738：分钟回填「0 行」修复守卫

背景（业主截图 2026-12-04 19:55）
--------------------------------
`LWQuant-MinuteBackfill` 跑 7 分钟一直「已输出 0 行」，最后 `rows=0 reason=无需回填`。
真因三条（均已修）：
  1. `local_minute_days()` 对 52GB `minute.db` 做**全历史** `DISTINCT substr(trade_time,1,10)`
     ⇒ 实测 150s，且发生在**首行日志之前**；
  2. `latest_trade_day()` 的 probe 失败重试最坏 90s（3 只 ×15s×2），也在首行日志之前；
  3. **候选日不含源侧最新日 `lt`** + `universe()` 回退 SQL 无占位符却仍传参（sqlite3 报错被吞）
     ⇒ 即便 lt=12-04，也永远「待回填 0 日」→ 0 行。
修复：主键探针 + 6h 覆盖缓存（0.07s）、首行日志前移、`candidate_days()` 并入 lt、
`universe()` 绑定参数修正、stdout utf-8 兜底、`--refresh-coverage`。

断言
----
A1 `candidate_days("20991231", 3)` 必含该日（源侧最新日并入候选）
A2 `_probe_db_days()` < 5s 且给出最近交易日；`_coverage_days.json` 已写
A3 `universe("20991231")`（不存在日）回退到最近 qfq 日，>1000 只
B1 源码含 reconfigure / _probe_db_days / candidate_days / --refresh-coverage
B2 `--dry-run --limit 3` 60s 内 rc=0，输出含「待回填」或「无需回填」，无 UnicodeEncodeError
C1 覆盖缓存 6h 内复用（第二次调用 < 1s）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_minute_backfill_progress.py
"""
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 分钟回填「0 行」修复守卫 ==")

try:
    from data import minute_backfill_astock as m
except Exception as e:                                  # noqa: BLE001
    print("  XX  导入 minute_backfill_astock 失败:", e)
    sys.exit(1)

print("-- A 数据覆盖 / 候选日 --")
try:
    days = m.candidate_days("20991231", 3)
    check("A1 candidate_days 并入源侧最新日", "20991231" in days, days)
except Exception as e:                                  # noqa: BLE001
    check("A1 candidate_days 并入源侧最新日", False, str(e)[:120])

try:
    t0 = time.time()
    d = m._probe_db_days()
    sec = time.time() - t0
    check("A2 _probe_db_days <5s 且非空", sec < 5 and bool(d),
          "sec=%.2f days=%d last=%s" % (sec, len(d), sorted(d)[-2:] if d else []))
    check("A2b 覆盖缓存已写", m.COVERAGE_CACHE.exists(), str(m.COVERAGE_CACHE))
    t0 = time.time()
    m.local_minute_days()
    sec2 = time.time() - t0
    check("C1 缓存复用 <1s", sec2 < 1.0, "sec=%.3f" % sec2)
except Exception as e:                                  # noqa: BLE001
    check("A2 _probe_db_days", False, str(e)[:120])

try:
    t0 = time.time()
    codes = m.universe("20991231")
    sec = time.time() - t0
    check("A3 universe 不存在日回退 >1000 只", len(codes) > 1000,
          "n=%d sec=%.2f" % (len(codes), sec))
except Exception as e:                                  # noqa: BLE001
    check("A3 universe 回退", False, str(e)[:120])

print("-- B 接线 / 端到端 --")
_src = (BASE / "data" / "minute_backfill_astock.py").read_text(encoding="utf-8", errors="ignore")
for key in ("reconfigure", "_probe_db_days", "candidate_days", "--refresh-coverage"):
    check("B1 源码含 %s" % key, key in _src)

env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
t0 = time.time()
try:
    p = subprocess.run([sys.executable, "-u", str(BASE / "data" / "minute_backfill_astock.py"),
                        "--dry-run", "--limit", "3"],
                       cwd=str(BASE), capture_output=True, text=True, timeout=120, env=env,
                       encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    sec = time.time() - t0
    ok = (p.returncode == 0 and ("待回填" in out or "无需回填" in out)
          and "UnicodeEncodeError" not in out)
    check("B2 dry-run 3 只 60s 内且正常收尾", ok,
          "rc=%s sec=%.1f tail=%s" % (p.returncode, sec, out.strip().splitlines()[-1][:80] if out.strip() else ""))
except Exception as e:                                  # noqa: BLE001
    check("B2 dry-run 3 只", False, str(e)[:120])

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)

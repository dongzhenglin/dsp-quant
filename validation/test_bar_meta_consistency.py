# -*- coding: utf-8 -*-
r"""validation/test_bar_meta_consistency.py — ★R683：`bar_meta` 必须与真实行数一致

为什么有这一组（2026-11-27 实测）
--------------------------------
`data/cache.py::put_daily`（单只）会维护 `bar_meta`，但**批量路径 `put_daily_batch` 原来不维护** ——
而每日增量走的正是批量路径。后果（修前）：

```
bar_meta 17,062 条 ｜ daily_bar 分组 17,062 条（无缺失）
漂移 5,109 条：rows 不符 2,533 + 起止日不符 2,576
样例 002717.SZ none：meta rows=2,512 / 起止 2016-01-04~ / 实际 2,908 / 2014-02-19~
```

⇒ `covers()` 与 `MAX(end_date)` 的读者看到**缩水的覆盖**（重复拉取；`bulk_loader_akshare`
把 `MAX(end_date)` 当"已入库最后交易日"，判断偏保守）。已修源头（`put_daily_batch` 维护 meta）
并用 `scripts/fix_bar_meta_rows.py --apply` 重算存量 **5,109 条**（复核不一致 0）。

判据：
  A1 反证：`drift_kind()` 三态判定（一致 / rows 不符 / 起止日不符）
  B1 全量 `(code, adjust)` 的 meta 与真实行数 **逐条一致**（rows/起止日），漂移 ≤ 登记上界 0
  B2 `bar_meta` 覆盖 `daily_bar` 的**全部** `(code, adjust)` 分组（不得有缺失）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_bar_meta_consistency.py（约 12 秒）
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
BARS = BASE / "data" / "cache" / "bars.db"
DRIFT_MAX = 0          # ★R683 修完存量后为 0；涨了说明又有路径不维护 meta
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def drift_kind(meta_row, real_row):
    """纯函数：返回 'missing' | 'rows' | 'dates' | None(一致)。"""
    if meta_row is None:
        return "missing"
    s, e, n = meta_row
    dmin, dmax, cnt = real_row
    if n != cnt:
        return "rows"
    if (s or "") != (dmin or "") or (e or "") != (dmax or ""):
        return "dates"
    return None


print("== R683 组：bar_meta 与真实行数一致 ==")
print("-- A 反证 --")
check("A1 ★反证：一致 / rows 不符 / 起止日不符 / 缺失 四态",
      drift_kind(("2020-01-01", "2020-12-31", 5), ("2020-01-01", "2020-12-31", 5)) is None
      and drift_kind(("2020-01-01", "2020-12-31", 4), ("2020-01-01", "2020-12-31", 5)) == "rows"
      and drift_kind(("2020-01-02", "2020-12-31", 5), ("2020-01-01", "2020-12-31", 5)) == "dates"
      and drift_kind(None, ("2020-01-01", "2020-12-31", 5)) == "missing")

print("-- B 实测 --")
if not BARS.exists():
    print("  [SKIP] bars.db 不存在")
else:
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    try:
        meta = {(r[0], r[1]): (r[2], r[3], r[4]) for r in
                con.execute("SELECT code, adjust, start_date, end_date, rows FROM bar_meta")}
        real = {(r[0], r[1]): (r[2], r[3], r[4]) for r in con.execute(
            "SELECT code, adjust, MIN(date), MAX(date), COUNT(*) FROM daily_bar GROUP BY code, adjust")}
        bad = []
        for k, rv in real.items():
            kind = drift_kind(meta.get(k), rv)
            if kind:
                bad.append((k, kind))
        check("B1 meta 与真实行数逐条一致（rows/起止日），漂移 ≤ %d" % DRIFT_MAX, len(bad) <= DRIFT_MAX,
              "分组 %d ／ 漂移 %d ｜ 样本 %s" % (len(real), len(bad), bad[:5]))
        missing = [k for k in real if k not in meta]
        check("B2 bar_meta 覆盖 daily_bar 的全部 (code, adjust) 分组", not missing,
              "缺失 %d ｜ 样本 %s" % (len(missing), missing[:5]))
    except sqlite3.Error as e:
        check("B1/B2 可查询", False, str(e)[:80])
    finally:
        con.close()

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)

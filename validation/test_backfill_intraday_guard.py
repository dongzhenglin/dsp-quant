# -*- coding: utf-8 -*-
r"""validation/test_backfill_intraday_guard.py — ★2026-11-30：缺口补齐不得写「未收盘的今日」

为什么有这一组
--------------
2026-11-30 14:1x 的日链 `不复权价缺口体检+补齐` 把 **当日实时快照** 写成了 11-30 的日线 close
（bars.db 出现 4,832 行，`source=tencent-hist`）——开盘中的价格被当成收盘价，且不可回补。
修复：`data/backfill_none_bars.py::_closed_end` 在 15:05 前把 `--end` 收紧到昨天；`--force-intraday` 才放行。

断言
----
  A1 `_closed_end`：14:00 传今天 ⇒ 昨天；15:10 ⇒ 今天；显式过去日期不变；force 放行
  A2 静态：main 调 `_closed_end` 且带 `--force-intraday`
  A3 活体：15:05 前 bars.db 不得有「今天」的日线（有 ⇒ 红；收盘后跳过）
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_backfill_intraday_guard.py
"""
import io
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-30 未收盘写日线守卫 ==")
from data.backfill_none_bars import _closed_end                  # noqa: E402

check("A1 14:00 传今天 ⇒ 昨天", _closed_end("2026-11-30", now=datetime(2026, 11, 30, 14, 0)) == "2026-11-29")
check("A1b 15:10 ⇒ 今天", _closed_end("2026-11-30", now=datetime(2026, 11, 30, 15, 10)) == "2026-11-30")
check("A1c 显式过去日期不变", _closed_end("2026-11-27", now=datetime(2026, 11, 30, 14, 0)) == "2026-11-27")
check("A1d force 放行", _closed_end("2026-11-30", now=datetime(2026, 11, 30, 14, 0), force=True) == "2026-11-30")

src = io.open(BASE / "data" / "backfill_none_bars.py", encoding="utf-8").read()
check("A2 main 调 _closed_end + --force-intraday",
      "_closed_end(_raw_end" in src and "--force-intraday" in src)

# A3 活体（收盘前才有意义）
now = datetime.now()
if (now.hour, now.minute) < (15, 5):
    con = sqlite3.connect(str(BASE / "data" / "cache" / "bars.db"), timeout=30)
    n = con.execute("SELECT COUNT(*) FROM daily_bar WHERE date=?", (now.strftime("%Y-%m-%d"),)).fetchone()[0]
    con.close()
    check("A3 15:05 前 bars.db 无今日日线", n == 0, "rows=%d" % n)
else:
    print("  --  A3 收盘后跳过（当日日线合法）")

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_backfill_intraday_guard.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

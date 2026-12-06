# -*- coding: utf-8 -*-
"""validation/test_field_fill_rate.py — ★2026-11-08：**字段填充率**守卫（amount / turn）。

为什么需要
----------
2026-10-08 起 `bars.db::daily_bar` 的 `amount` 与 `turn` **整列变成 NULL**，一直持续到 11-08
（22 个交易日）。而既有守卫只看 `MAX(date)`：水位是当天 ⇒ **全绿**，没人发现整两列已经丢了。
后果是下游 `build_hist_mv.py`（用 `amount/turn` 反推流通市值）**两个月算不出新月份**，
直到有人去查 lag 才发现。⇒ 本守卫补上"列不能整片空"这条判据。

判据（两档 × 两字段）
--------------------
对**最近 N 个交易日**（默认 5）逐日算非空率：
  · `adjust='qfq'`（回测/因子主档）：`turn` ≥ 95%、`amount` ≥ 95%（沪深口径）
  · `adjust='none'`（不复权档）：`turn` ≥ 60%、`amount` ≥ 60%（该档历史上只有部分票有；
    原状是 68% / 0%，其中 amount 的 0% 是"整列丢失"被本守卫抓到的第一个实例）
★北交所（`.BJ`）单列：baostock 不覆盖 ⇒ **不算分母**（否则恒红），单独报数。

反证（判据必须有鉴别力）
------------------------
A1 合成「整列空」必须判红；A2 合成「刚好 95%」判绿、94.9% 判红（边界）。

用法：.venv\\Scripts\\python.exe -B -X utf8 validation\\test_field_fill_rate.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
BARS = BASE / "data" / "cache" / "bars.db"
PASSES, FAILS = [], []

NDAYS = 5
THRESH = {
    ("qfq", "turn"): 0.95,
    ("qfq", "amount"): 0.95,
    ("none", "turn"): 0.95,
    ("none", "amount"): 0.95,
}


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def verdict(rate, th):
    return rate >= th - 1e-9


print("== A 反证（判据有鉴别力）==")
check("A1 合成「整列空」必须判红", verdict(0.0, 0.95) is False)
check("A2a 合成「刚好 95%」判绿", verdict(0.95, 0.95) is True)
check("A2b 合成「94.9%」判红", verdict(0.949, 0.95) is False)

print("\n== B 实测（最近 %d 个交易日，北交所不计分母）==" % NDAYS)
if not BARS.exists():
    check("B0 bars.db 存在", False, str(BARS))
    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    sys.exit(1)

con = sqlite3.connect("file:" + BARS.as_posix() + "?mode=ro", uri=True, timeout=60)
try:
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT ?", (NDAYS,))]
    check("B0 取到最近 %d 个交易日" % NDAYS, len(dates) == NDAYS, str(dates[:3]))

    for adj, field in (("qfq", "turn"), ("qfq", "amount"), ("none", "turn"), ("none", "amount")):
        th = THRESH[(adj, field)]
        worst = None
        bad = []
        for d in dates:
            # 北交所（.BJ）不进分母：baostock/多数历史源不覆盖，混进来会恒红
            n, nn, nbj = con.execute(
                "SELECT COUNT(*), "
                "SUM(CASE WHEN code NOT LIKE '%%.BJ' AND %s IS NOT NULL THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN code LIKE '%%.BJ' THEN 1 ELSE 0 END) "
                "FROM daily_bar WHERE date=? AND adjust=? AND volume > 0" % field,
                (d, adj)).fetchone()
            base = (n or 0) - (nbj or 0)
            rate = (nn or 0) / base if base > 0 else 0.0
            if worst is None or rate < worst[1]:
                worst = (d, rate, base)
            if not verdict(rate, th):
                bad.append("%s=%.1f%%" % (d, rate * 100))
        check("B1 %s 层 `%s` 非空率 ≥ %.0f%%（最近 %d 日）" % (adj, field, th * 100, len(dates)),
              not bad,
              "最低 %s=%.1f%%（分母 %d）%s" % (worst[0], worst[1] * 100, worst[2],
                                          ("｜不达标日 " + ", ".join(bad)) if bad else ""))
finally:
    con.close()

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)

# -*- coding: utf-8 -*-
r"""validation/test_as_of_semantics.py — ★R128：as_of 的「多」检查（与 R121 的「漏」互补）"""
import datetime as dt
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
DBS = ["limit_pool.db", "sentiment_ext.db", "hot_rank.db", "instrument.db", "sector.db", "consensus_snap.db"]
# ★例外表（自缩）：只登记「实测 as_of 含非交易日」的表，并写明理由
EXC = {"hot_rank.db::hot_rank_hithink_history": (None, "★按设计豁免（R386）：本表 as_of 用**上游回显的日历日**，不是交易日历 —— fetch_hithink_pools.py 头 ★3 明写：若强按「最近已收盘交易日」，PK (as_of, thscode) 会让假期内多天撞到同一个 as_of 并**互相覆盖（静默丢行）**。本表每过一个周末/假日自然 +1（R128 登记 9 → 2026-11-21 实测 17），**固定计数永远追不上** ⇒ 不参与计数。引用时须自 JOIN trading_calendar(is_trading_day=1)。")}


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def verdict_extra(n_bad, declared):
    return n_bad <= declared


def norm(x):
    return re.sub(r"[^0-9]", "", str(x))[:8]


def ro(p):
    return sqlite3.connect("file:" + Path(p).as_posix() + "?mode=ro", uri=True)


print("== R128 组：as_of 语义（非交易日 = 「多」）==")
print("-- A 反证 --")
check("A1 ★反证：未登记的 1 个非交易日 as_of 必须被判红（1 > 0）", verdict_extra(1, 0) is False)
check("A2 ★反证：登记为 8 的实测 8 必须放行（8 <= 8）", verdict_extra(8, 8) is True)
print("-- B 实测 --")
cal = ro(BASE / "data" / "cache" / "sector.db")
CAL = {norm(r[0]) for r in cal.execute("SELECT date FROM trading_calendar").fetchall()}
TRADING = {norm(r[0]) for r in cal.execute("SELECT date FROM trading_calendar WHERE is_trading_day = 1").fetchall()}
cal.close()
bad, det, seen = [], [], 0
for db in DBS:
    p = BASE / "data" / "cache" / db
    if not p.exists():
        continue
    c = ro(p)
    try:
        tabs = [r[0] for r in c.execute('SELECT name FROM sqlite_master WHERE type = ?', ('table',)).fetchall()]
        for tb in tabs:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + tb + ")").fetchall()]
            if "as_of" not in cols:
                continue
            days = [norm(r[0]) for r in c.execute("SELECT DISTINCT as_of FROM " + tb).fetchall()]
            days = [d for d in days if d in CAL]
            n_bad = sum(1 for d in days if d not in TRADING)
            seen += 1
            key = db + "::" + tb
            decl = EXC.get(key, (0, ""))[0]
            if decl is None:      # ★R386：declared=None ⇒ **按设计豁免**，不计入
                det.append("%s=%d(豁免)" % (tb, n_bad))
                continue
            if n_bad > decl:
                bad.append("%s 非交易日 as_of %d > 登记 %d" % (key, n_bad, decl))
            elif n_bad:
                det.append("%s=%d(已登记)" % (tb, n_bad))
    finally:
        c.close()
check("B1 含 as_of 的表：非交易日 as_of ≤ 登记（登记表自缩）", not bad,
      "扫描 %d 张表｜有值但已登记：%s%s" % (seen, "、".join(det) or "无", ("｜★不符 " + str(bad)) if bad else ""))
check("B2 例外表每条都有理由（可解释才允许登记）", all(w for _, w in EXC.values()))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)

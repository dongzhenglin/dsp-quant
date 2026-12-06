# -*- coding: utf-8 -*-
r"""scripts/snapshot_sweep.py — ★R165 建、★R170 增「同域第二源交叉」

扫 data/cache/*.db 的快照/按日表，按**交易日历**算「应有交易日数」，列出稀疏候选；
★R170：对每个候选，在本库内找**同域第二张表**做交叉 ⇒ 给出 **已确认（漏采）/ 待定** 分档。

★判读须知（R179/R180 沉淀，**结论前必读**）：
  1. 本工具**只给候选**，不给结论；结论前必须用「**表内自洽 + 区间核对**」复核（R177/R178 教训）。
  2. 「已确认」= 同库其它表当天有数据 ⇒ **线索**（事件驱动域不等于漏采）；两张表**同时缺** + **按年均匀** ⇒ 更可能**制度性**。
  3. ★**北向域**（north_flow / hsgt_flow）必须排除**港股休市日**（圣诞/受难节/复活节/佛诞…每年 4~9 天）：
     实测 `hsgt_flow_daily` 缺 90 天、`north_flow_daily` 缺 97 天 = **25 真漏采 + 72 港股休市**（R180 闭合，无剩余）。
  4. ★**样例日期是最终裁判**：把缺的那几天打出来一看，节假日/停市日一目了然。
  5. ★缺口分类要**做到无剩余**（如 97 = 25 + 72 + 0）才算定案。

用法：.venv\Scripts\python.exe -B -X utf8 scripts\snapshot_sweep.py [最少缺失天数，默认 20]
"""
import re
import sqlite3
import sys
from pathlib import Path

R = Path(__file__).resolve().parent.parent
MIN_MISS = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 20
DCOLS = ("as_of", "asof", "date", "trade_date")   # ★R205：补 asof（与守卫同口径）


def ro(p):
    return sqlite3.connect("file:" + Path(p).as_posix() + "?mode=ro", uri=True)


def day_set(con, tab, col):
    return {re.sub(r"[^0-9]", "", str(d))[:8] for (d,) in con.execute("SELECT DISTINCT %s FROM %s" % (col, tab)) if d}


def pick_col(con, tab):
    cols = {r[1].lower() for r in con.execute("PRAGMA table_info(%s)" % tab)}
    return next((c for c in DCOLS if c in cols), None)


c = ro(R / "data/cache/sector.db")
# ★R170 修正：日历必须**只取交易日**（漏掉 WHERE 会把周末/假日算成缺口）
CAL = sorted(re.sub(r"[^0-9]", "", str(d))[:8]
             for (d,) in c.execute("SELECT date FROM trading_calendar WHERE is_trading_day = 1") if d)
c.close()
print("交易日历 = %d 天 ｜ 阈值 = 缺 ≥ %d 交易日" % (len(CAL), MIN_MISS))
out = []
for db in sorted((R / "data/cache").glob("*.db")):
    try:
        con = ro(db)
        tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type=?", ("table",))]
        sets = {}
        for t in tabs:
            if t.startswith("sqlite_"):
                continue
            col = pick_col(con, t)
            if col:
                sets[t] = (col, day_set(con, t, col))
        for t, (col, ds) in sets.items():
            ds = {d for d in ds if len(d) == 8}
            if not ds:
                continue
            lo, hi = min(ds), max(ds)
            span = [d for d in CAL if lo <= d <= hi]
            if len(span) < 20:
                continue
            miss = [d for d in span if d not in ds]
            if len(miss) >= MIN_MISS:
                # ★R170：同库第二源交叉
                other = set()
                for t2, (c2, d2) in sets.items():
                    if t2 != t:
                        other |= d2
                conf = [d for d in miss if d in other]
                out.append((len(miss), db.name, t, col, len(ds), len(span), len(conf), lo, hi))
        con.close()
    except Exception as e:
        print("  [跳过] %s：%s" % (db.name, str(e)[:40]))
out.sort(reverse=True)
print("★稀疏候选：%d 个（★已确认 = 同库其它表在当天有数据）" % len(out))
for miss, dbn, t, col, nd, span, conf, lo, hi in out:
    print("   %-20s %-26s %-10s 天=%3d/%3d ｜ 缺 %3d ｜ ★已确认 %3d ｜ 待定 %3d ｜ %s~%s"
          % (dbn, t, col, nd, span, miss, conf, miss - conf, lo, hi))
# ★R183：北向域净缺口（自动排除港股休市日 = 在 trading_calendar 有、在 hsgt 无的日子）
try:
    con = ro(R / "data/cache/north_flow.db")
    hsgt = day_set(con, "hsgt_flow_daily", "trade_date")
    con.close()
    for _t in ("north_flow_daily", "hsgt_flow_daily"):
        _c = ro(R / "data/cache/north_flow.db")
        _ds = {d for d in day_set(_c, _t, "trade_date") if len(d) == 8}
        _c.close()
        _lo, _hi = min(_ds), max(_ds)
        _span = [d for d in CAL if _lo <= d <= _hi]
        _miss = [d for d in _span if d not in _ds]
        _hk = [d for d in _miss if d not in hsgt]
        print("★北向净缺口 %-18s %s~%s ｜ 缺 %3d ｜ ★港股休市 %3d ｜ ★真漏采 %3d" % (_t, _lo, _hi, len(_miss), len(_hk), len(_miss) - len(_hk)))
except Exception as _e:
    print("  [北向净缺口] 跳过：%s" % str(_e)[:50])

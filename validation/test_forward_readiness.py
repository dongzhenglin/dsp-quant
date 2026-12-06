# -*- coding: utf-8 -*-
r"""validation/test_forward_readiness.py — ★前向数据就绪体检守卫

断言
----
  A 真实库：tick_dist 每日 ≥50 只、etf_option_iv 4 标的；两者仍 accumulating（<60 日）
  B 合成 60 日 ×50 只 → tick_dist ready
  C 合成 60 日 ×4 标的 → etf ready
  D 输出 JSON 存在且含阈值
  E 本组已登记 validation/README.md
"""
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 前向数据就绪体检组 ==")
import data.forward_data_readiness as fr   # noqa: E402

r = fr.build()
check("A1 tick_dist 每日 ≥100 只", r["tick_dist"].get("min_codes_per_day", 0) >= 100, r["tick_dist"])
check("A2 etf 4 标的", r["etf_option_iv"].get("underlyings") == 4, r["etf_option_iv"])
check("A3 两者仍 accumulating", r["tick_dist"].get("status") == "accumulating"
      and r["etf_option_iv"].get("status") == "accumulating")

_tmp = Path(tempfile.mkdtemp(prefix="fwd_test_"))
_tick = _tmp / "tick.db"
con = sqlite3.connect(_tick)
con.execute("CREATE TABLE tick_dist_daily (date TEXT, code TEXT, n_trades INTEGER)")
rows = []
for i in range(60):
    d = f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}"
    for j in range(100):
        rows.append((d, f"{j:06d}", 100))
con.executemany("INSERT INTO tick_dist_daily VALUES (?,?,?)", rows)
con.commit(); con.close()
_etf = _tmp / "etf.db"
con = sqlite3.connect(_etf)
con.execute("CREATE TABLE etf_option_iv (date TEXT, contract TEXT, underlying TEXT)")
rows = []
for i in range(60):
    d = f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}"
    for u in ("510050", "510300", "510500", "588000"):
        rows.append((d, f"{u}-{i}", u))
con.executemany("INSERT INTO etf_option_iv VALUES (?,?,?)", rows)
con.commit(); con.close()

old = (fr.TICK, fr.ETF, fr.OUT)
fr.TICK, fr.ETF, fr.OUT = _tick, _etf, _tmp / "out.json"
try:
    s = fr.build()
    check("B1 合成 60 日 ×100 只 → tick ready", s["tick_dist"].get("ready") is True, s["tick_dist"])
    check("C1 合成 60 日 ×4 标的 → etf ready", s["etf_option_iv"].get("ready") is True, s["etf_option_iv"])
    check("D1 输出 JSON 含阈值", s["thresholds"]["min_days"] == 60 and Path(fr.OUT).exists())
finally:
    fr.TICK, fr.ETF, fr.OUT = old

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记 validation/README.md", "test_forward_readiness.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

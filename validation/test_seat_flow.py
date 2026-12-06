# -*- coding: utf-8 -*-
r"""validation/test_seat_flow.py — ★龙虎榜席位行为分类（账户级公开代理）守卫

断言
----
  A 席位分类：机构专用/股通/游资席位（章盟主）/东财拉萨/普通营业部
  B 近窗：只取 date 前约 45 天内的记录，古早记录不计
  C 确认规则：中期型看机构净买、短线型看游资净买；只标注不剔除
  D 真实库：行数≥10万、2018~2026、类别列齐全
  E 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_seat_flow.py
"""
import io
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


print("== 龙虎榜席位行为分类组 ==")
from strategy.seat_flow_classifier import (classify, load_flow, annotate,   # noqa: E402
                                            rank_with_seat_confirm, DB)

check("A1 机构专用 → inst", classify("机构专用") == "inst")
check("A2 深股通专用 → north", classify("深股通专用") == "north")
check("A3 章盟主席位 → hot",
      classify("国泰君安证券股份有限公司上海江苏路证券营业部") == "hot")
check("A4 东财/拉萨（非 23 席游资）→ retail",
      classify("某某证券股份有限公司拉萨营业部") == "retail")
check("A5 普通营业部 → other",
      classify("某某证券股份有限公司某地营业部") == "other")

_tmp = Path(tempfile.mkdtemp(prefix="seat_flow_test_"))
_db = _tmp / "seat_flow.db"
con = sqlite3.connect(_db)
con.execute("""CREATE TABLE seat_flow_daily (
    code TEXT, date TEXT, inst_net REAL, north_net REAL, hot_net REAL,
    retail_net REAL, total_net REAL)""")
rows = [
    ("000001", "2026-11-20", 100.0, 10.0, 1.0, 0.0, 111.0),
    ("000001", "2026-11-25", 200.0, 20.0, 2.0, 0.0, 222.0),
    ("000001", "2026-12-01", -50.0, 30.0, 3.0, 0.0, -17.0),
    ("000001", "2020-01-01", 9999.0, 0.0, 0.0, 0.0, 9999.0),
    ("000002", "2026-12-01", -100.0, 0.0, 0.0, 0.0, -100.0),
]
con.executemany("INSERT INTO seat_flow_daily VALUES (?,?,?,?,?,?,?)", rows)
con.commit()
con.close()

f = load_flow(["000001.SZ"], "2026-12-03", lookback=20, db_path=_db)
check("B1 近窗只算 3 条（排除 2020 古早）",
      f.get("000001", {}).get("n_days") == 3, f.get("000001"))
check("B2 近窗净买合计", f.get("000001", {}).get("inst_net") == 250.0
      and f.get("000001", {}).get("hot_net") == 6.0, f.get("000001"))

_mid = annotate([{"code": "000001.SZ", "otype": "quality_gap"}], "2026-12-03",
                db_path=_db)[0]
_short = annotate([{"code": "000001.SZ", "otype": "breakout"}], "2026-12-03",
                  db_path=_db)[0]
check("C1 中期型看机构净买（250>0 → True）", _mid.get("seat_confirm") is True,
      _mid.get("seat_confirm"))
check("C2 短线型看游资净买（6>0 → True）", _short.get("seat_confirm") is True,
      _short.get("seat_confirm_role"))
check("C3 只标注不剔除（仍 1 只）", len([_mid]) == 1)

_rank = rank_with_seat_confirm(
    [{"code": "000002.SZ", "score": 80.1}, {"code": "000001.SZ", "score": 80.2}],
    "2026-12-03", score_key="score", bucket=0.5, db_path=_db)
check("C4 同分桶内机构净买为正优先",
      [x["code"] for x in _rank] == ["000001.SZ", "000002.SZ"],
      [(x["code"], x.get("seat_confirm_value")) for x in _rank])

if DB.exists():
    c = sqlite3.connect(DB)
    n, mn, mx, nc = c.execute("select count(*), min(date), max(date), count(distinct code) "
                              "from seat_flow_daily").fetchone()
    cols = {d[1] for d in c.execute("pragma table_info(seat_flow_daily)")}
    c.close()
    check("D1 真实库行数≥10万/2018~2026", n >= 100000 and str(mn) <= "2018-12-31"
          and str(mx) >= "2026-12-01", f"{n}/{mn}~{mx}")
    check("D2 类别列齐全",
          {"inst_net", "north_net", "hot_net", "retail_net", "total_net"}.issubset(cols))
else:
    check("D0 真实库存在", False, str(DB))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记 validation/README.md", "test_seat_flow.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

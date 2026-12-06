# -*- coding: utf-8 -*-
r"""validation/test_ownership_confirm.py — ★股东户数确认（PIT）守卫

断言
----
  A 临时库：最新公告日选择、单季集中度、两期集中度
  B 未来公告日不得被取到（PIT）
  C annotate：有数据 → holder_confirm；无数据 → None/False
  D 真实库：600519 可取到、ann_date ≤ 查询日
  E 本组已登记 validation/README.md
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


print("== 股东户数确认组 ==")
from strategy.ownership_confirm import load_holder, annotate, DB   # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="owner_test_"))
_db = _tmp / "gdhs.db"
con = sqlite3.connect(_db)
con.execute("CREATE TABLE gdhs (code TEXT, period TEXT, ann_date TEXT, holder_num REAL, holder_chg_pct REAL)")
con.executemany("INSERT INTO gdhs VALUES (?,?,?,?,?)", [
    ("000001", "2025-12-31", "2026-03-20", 120.0, None),
    ("000001", "2026-03-31", "2026-04-25", 110.0, -8.33),
    ("000001", "2026-06-30", "2026-08-25", 100.0, -9.09),
    ("000001", "2026-09-30", "2026-10-28", 90.0, -10.0),   # 最新
    ("000001", "2026-12-31", "2027-03-01", 80.0, -11.0),   # 未来公告日
])
con.commit()
con.close()

h = load_holder(["000001.SZ"], "2026-12-04", db_path=_db).get("000001", {})
check("A1 最新公告日=2026-09-30（不是未来 2027-03-01）", h.get("ann_date") == "2026-10-28", h)
check("A2 单季集中度 = 10.0", h.get("holder_chg_q") == 10.0, h.get("holder_chg_q"))
check("A3 两期集中度 = 1-90/110 = 0.1818",
      h.get("holder_concentration_2q") is not None
      and abs(h["holder_concentration_2q"] - (1 - 90 / 110)) < 1e-9,
      h.get("holder_concentration_2q"))

h2 = load_holder(["000001"], "2026-06-01", db_path=_db).get("000001", {})
check("B1 PIT：2026-06-01 只能看到 2026-03-31 期", h2.get("ann_date") == "2026-04-25", h2)

items = annotate([{"code": "000001.SZ"}, {"code": "999999.SZ"}], "2026-12-04", db_path=_db)
check("C1 有数据 → holder_confirm=True", items[0].get("holder_confirm") is True, items[0])
check("C2 无数据 → None/False", items[1].get("holder_confirm") is False
      and items[1].get("holder_chg_q") is None, items[1])

if DB.exists():
    r = load_holder(["600519.SH"], "2026-12-04").get("600519", {})
    check("D1 真实库 600519 可取到且 ann_date≤查询日",
          bool(r) and str(r.get("ann_date")) <= "2026-12-04", r)
else:
    check("D0 真实库存在", False, str(DB))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记 validation/README.md", "test_ownership_confirm.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

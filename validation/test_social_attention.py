# -*- coding: utf-8 -*-
r"""validation/test_social_attention.py — ★社交热度/拥挤风险旗守卫

断言
----
  A 临时库：20d 涨停池累计、热榜最低、电报次数、拥挤判定
  B limit_pool 过期（最新日期早于查询日 10 天）→ None，不填 0
  C annotate：有数据/无数据分别落字段
  D 真实库：600127 在 2026-10-01 为拥挤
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


print("== 社交热度/拥挤风险旗组 ==")
from strategy.social_attention import load_attention, annotate, DB   # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="social_test_"))
_db = _tmp / "social.db"
con = sqlite3.connect(_db)
con.execute("""CREATE TABLE stock_sentiment_daily (
    date TEXT, code TEXT, ths_rank INTEGER, east_rank INTEGER, hithink_rank INTEGER,
    telegraph_mentions INTEGER, limit_pool_cnt INTEGER)""")
con.executemany("INSERT INTO stock_sentiment_daily VALUES (?,?,?,?,?,?,?)", [
    ("2026-11-25", "000001", 5, None, None, 1, 1),
    ("2026-11-26", "000001", 3, None, None, 0, 1),
    ("2026-11-27", "000001", 2, None, None, 0, 1),
    ("2026-11-25", "000002", 50, None, None, 0, 0),
])
con.commit()
con.close()

a = load_attention(["000001.SZ"], "2026-12-01", days=45, db_path=_db).get("000001", {})
check("A1 涨停池 3 次", a.get("limit_20d") == 3, a)
check("A2 热榜最低 2 / 电报 1 / 拥挤=True",
      a.get("rank_min") == 2 and a.get("tel_20d") == 1 and a.get("social_crowding") is True, a)

b = load_attention(["000001"], "2027-01-10", days=45, db_path=_db).get("000001", {})
check("B1 limit_pool 过期 → None", b.get("limit_20d") is None and b.get("limit_stale") is True, b)

items = annotate([{"code": "000001.SZ"}, {"code": "999999.SZ"}], "2026-12-01", db_path=_db)
check("C1 有数据 → 字段齐全", items[0].get("social_crowding") is True
      and items[0].get("social_limit_20d") == 3, items[0])
check("C2 无数据 → None/False", items[1].get("social_crowding") is None
      and items[1].get("social_limit_20d") is None, items[1])

if DB.exists():
    r = load_attention(["600127.SH"], "2026-10-01").get("600127", {})
    check("D1 真实库 600127 为拥挤", r.get("social_crowding") is True
          and (r.get("limit_20d") or 0) >= 3, r)
else:
    check("D0 真实库存在", False, str(DB))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记 validation/README.md", "test_social_attention.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

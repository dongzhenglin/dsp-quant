# -*- coding: utf-8 -*-
r"""validation/test_import_contract.py — ★R392 组：导入结果契约 + 幂等比对

为什么有这一组（2026-11-21，借鉴 khQuant `stock_db.py:568 _incoming_rows_unchanged`）
------------------------------------------------------------------------------
`INSERT OR REPLACE` 把「覆盖同值」也计成一次写 ⇒ 「写库完成 N 行」无法证明这次真写了新数据。
本轮新增 `data/import_contract.py`：七类计数契约 + SQLite 反连接比对（null-safe）。
本组钉住三件事：① 比对判据本身（改动/NULL/缺行 必须被抓）；② 契约行可被机器解析；
③ 三个消费点真的接了（静态接线 + 真实库只读自比对）。

断言
----
  A1 反证：改一个值 ⇒ diff=1；反连接必须抓到
  A2 反证：NULL 与 0 必须算差异（null-safe `IS NOT`）
  A3 反证：库内多一行 ⇒ exact=False / missing=1
  B1 契约行含七类计数 + failed_codes（机器可读）
  B2 真实库只读自比对：bars.db 取一段行再比回去 ⇒ diff=0（判据不会"恒判差异"）
  C1 接线：`incremental_daily_astock.py` 有 compare_frame/--skip-identical；
     `minute_backfill_astock.py` 有 compare_parquet/classify_day
  D1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_import_contract.py
"""
import io
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R392 组：导入结果契约 + 幂等比对 ==")
print("-- A 反证 --")
import pandas as pd                                        # noqa: E402

from data.import_contract import CATEGORIES, Result, compare_frame   # noqa: E402

con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE t (code TEXT, date TEXT, close REAL, updated_at TEXT)")
con.executemany("INSERT INTO t VALUES (?,?,?,?)",
                [("A", "2026-01-02", 10.0, "x"), ("B", "2026-01-02", 20.0, "x")])
df = pd.DataFrame({"code": ["A", "B"], "date": ["2026-01-02", "2026-01-02"],
                   "close": [10.0, 20.0]})
kw = dict(time_col="date", window=("2026-01-02", "2026-01-02"))
r1 = compare_frame(con, "t", df, ["code", "date"], ["close"], **kw)
check("A1-a 同值 ⇒ diff=0 / identical=2", r1["diff"] == 0 and r1["identical"] == 2, r1)
df2 = df.copy(); df2.loc[1, "close"] = 20.5
r2 = compare_frame(con, "t", df2, ["code", "date"], ["close"], **kw)
check("A1-b 改一个值 ⇒ diff=1", r2["diff"] == 1, r2)

con.execute("CREATE TABLE u (code TEXT, date TEXT, v REAL)")
con.execute("INSERT INTO u VALUES ('A','d',NULL)")
rn = compare_frame(con, "u", pd.DataFrame({"code": ["A"], "date": ["d"], "v": [0.0]}),
                   ["code", "date"], ["v"], time_col="date", window=("d", "d"))
check("A2 NULL vs 0 算差异（null-safe）", rn["diff"] == 1, rn)

r3 = compare_frame(con, "t", df.iloc[:1], ["code", "date"], ["close"], **kw)
check("A3 库内多一行 ⇒ exact=False / missing=1",
      r3["exact"] is False and r3["missing"] == 1, r3)

print("-- B 契约与真实库 --")
res = Result("tencent", "1d", ("2026-11-20", "2026-11-20"))
res.written, res.identical = 3, 4997
res.add_failed(["000001.SZ"], n=1)
line = res.line()
check("B1 契约行含七类 + failed_codes",
      all(k + "=" in line for k in CATEGORIES) and "failed_codes=[000001.SZ]" in line, line)

bars = BASE / "data" / "cache" / "bars.db"
if not bars.exists():
    check("B2 真实库存在", False, str(bars))
else:
    ro = sqlite3.connect("file:%s?mode=ro" % bars.as_posix(), uri=True)
    d = ro.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    rows = ro.execute(
        "SELECT code,date,open,high,low,close,volume,amount FROM daily_bar "
        "WHERE date=? AND adjust='qfq' ORDER BY code LIMIT 50", (d,)).fetchall()
    ro.close()
    dfr = pd.DataFrame(rows, columns=["code", "date", "open", "high", "low",
                                      "close", "volume", "amount"])
    ro = sqlite3.connect("file:%s?mode=ro" % bars.as_posix(), uri=True)
    rb = compare_frame(ro, "daily_bar", dfr,
                       ["code", "date"],
                       ["open", "high", "low", "close", "volume", "amount"],
                       extra="AND adjust='qfq'", time_col="date",
                       window=(d, d), exact_range=True)
    ro.close()
    check("B2 真实库只读自比对 ⇒ diff=0（判据不恒判差异）",
          rb["diff"] == 0 and rb["incoming"] == 50, rb)

print("-- C 接线 --")
src = io.open(BASE / "data" / "incremental_daily_astock.py", encoding="utf-8").read()
check("C1 增量日线接了 compare_frame + --skip-identical",
      "compare_frame(" in src and "--skip-identical" in src)
src2 = io.open(BASE / "data" / "minute_backfill_astock.py", encoding="utf-8").read()
check("C2 分钟回填接了 compare_parquet + classify_day",
      "compare_parquet(" in src2 and "classify_day(" in src2)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("D1 本组已登记进 validation/README.md", "test_import_contract.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

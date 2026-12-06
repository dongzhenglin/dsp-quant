# -*- coding: utf-8 -*-
r"""validation/test_qfq_early.py — ★2026-12-02 R735：qfq 2000-2001 早期异常与因子库守卫

背景
----
R734 遗留两条：① qfq 2000-2001 少量早期复权口径异常；② `adjustment_factors` 表不在 bars.db。
R735 评审：33 行 qfq 超限 = 25 行「首行无前收 ⇒ pct 无定义」+ 8 行「真实除权/无 raw 对照」；
25 行已清空 pct（`data/fix_qfq_early.py`），8 行登记；因子表是**独立契约库**（58,209 行，设计如此）。

断言
----
A1 清理备份存在（logs/fix_qfq_early_*.csv，25 行）；逐行回查 qfq 的 pct/preclose 均已为 NULL
A2 登记表 KNOWN 恰 8 条且每条理由 ≥8 字（防「登记表越用越宽」/空理由）
B1 adjustment_factors.db：表存在、行数 ≥50,000、adjustment_type 均为 qfq
B2 `load_factors(["000058.SZ"])` 非空；`derive_qfq` 冒烟（3 行 raw → 同长度、含 OHLC）
C1 脚本与评审文档存在

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_qfq_early.py
"""
import csv
import glob
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  " + name + "（SKIP: " + str(why) + "）")


print("== qfq 早期异常 / 因子库守卫 ==")

print("-- A 清理与登记 --")
baks = sorted(glob.glob(str(BASE / "logs" / "fix_qfq_early_*.csv")))
if not baks:
    skip("A1 备份回查", "logs/fix_qfq_early_*.csv 不存在")
else:
    with open(baks[-1], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    con = sqlite3.connect("file:%s?mode=ro" % (BASE / "data" / "cache" / "bars.db").as_posix(), uri=True)
    bad = 0
    for r in rows:
        got = con.execute("SELECT pct_chg,preclose FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'",
                          (r["code"], r["date"])).fetchone()
        if not got or got[0] is not None or got[1] is not None:
            bad += 1
    con.close()
    check("A1 备份逐行回查（pct/preclose 均已 NULL）", bad == 0 and len(rows) >= 20,
          "rows=%d bad=%d ｜ %s" % (len(rows), bad, Path(baks[-1]).name))

try:
    import ast
    src = (BASE / "data" / "fix_qfq_early.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    known = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "KNOWN":
            known = ast.literal_eval(node.value)
    check("A2 登记表恰 8 条且理由充足", len(known) == 8 and all(len(str(v)) >= 8 for v in known.values()),
          "n=%d" % len(known))
except Exception as e:                                  # noqa: BLE001
    check("A2 登记表", False, str(e)[:120])

print("-- B 复权因子契约库 --")
AF = BASE / "data" / "cache" / "adjustment_factors.db"
if not AF.exists():
    skip("B1 因子库", str(AF))
    skip("B2 读路径", "同上")
else:
    con = sqlite3.connect("file:%s?mode=ro" % AF.as_posix(), uri=True)
    n = con.execute("SELECT COUNT(*) FROM adjustment_factors").fetchone()[0]
    types = con.execute("SELECT DISTINCT adjustment_type FROM adjustment_factors").fetchall()
    con.close()
    check("B1 因子库可读且 ≥5 万行 / 均为 qfq", n >= 50000 and types == [("qfq",)],
          "rows=%d types=%s" % (n, types))
    try:
        from data import adjustment_factors as af
        fs = af.load_factors(["000058.SZ"])
        import pandas as pd
        raw = pd.DataFrame({"code": ["000058.SZ"] * 3,
                            "date": ["2000-03-30", "2000-03-31", "2000-04-03"],
                            "open": [30.0, 34.5, 28.6], "high": [34.5, 36.5, 28.6],
                            "low": [30.0, 34.5, 28.6], "close": [34.5, 35.0, 28.65]})
        q = af.derive_qfq(raw, fs)
        check("B2 load_factors/derive_qfq 冒烟", bool(fs.get("000058.SZ")) and q is not None
              and len(q) == 3 and "close" in q.columns, "events=%d" % len(fs.get("000058.SZ", [])))
    except Exception as e:                              # noqa: BLE001
        check("B2 load_factors/derive_qfq 冒烟", False, str(e)[:120])
    # B3 除权事件表（R737）
    try:
        con = sqlite3.connect("file:%s?mode=ro" % AF.as_posix(), uri=True)
        n_ev = con.execute("SELECT COUNT(*) FROM exrights_events").fetchone()[0]
        span = con.execute("SELECT MIN(ex_date),MAX(ex_date) FROM exrights_events").fetchone()
        r58 = con.execute("SELECT k_formula,k_obs,verified FROM exrights_events WHERE code='000058.SZ' "
                          "AND ex_date='2000-04-03'").fetchone()
        con.close()
        check("B3 除权事件表 ≥5000 行且覆盖 1996-2005、000058 事件在表",
              n_ev >= 5000 and span[0] >= "1996-01-01" and span[1] <= "2005-12-31" and bool(r58),
              "rows=%d span=%s 000058=%s" % (n_ev, span, r58))
    except Exception as e:                              # noqa: BLE001
        check("B3 除权事件表", False, str(e)[:120])

print("-- C 文档与接线 --")
check("C1 清理脚本存在", (BASE / "data" / "fix_qfq_early.py").exists())
check("C2 评审文档存在", (BASE / "docs" / "qfq早期异常评审_20261202.md").exists())

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)

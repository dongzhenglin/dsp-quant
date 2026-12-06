# -*- coding: utf-8 -*-
r"""validation/test_deep_dive.py — ★2026-11-30 P0-2：个股深挖六阶段

断言
----
  A1 全量 provider ⇒ 六阶段 6 个 ok；正文带 [E#]/[C#]；note 为 complete
  A2 缺财务/估值 ⇒ 对应阶段 gap、gaps 非空、**不补零**；note 标 incomplete
  A3 PE 口径冲突（市值/净利润 vs pe_ttm 偏差>20%）⇒ 该阶段 gaps 报冲突
  A4 报告每个数字可被 verify_report 认可（无裸数字）
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_deep_dive.py
"""
import io
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-30 个股深挖组 ==")
from research import notes as N                                  # noqa: E402
from research.deep_dive import run_deep_dive                     # noqa: E402

con = N.connect(Path(tempfile.mkdtemp(prefix="dd_")) / "r.db")
N.init(con)
full = {"profile": {"name": "测试公司", "industry": "白酒", "market": "A"},
        "finance": {"revenue": 1000, "net_profit": 200, "roe": 0.25, "report_date": "2026-09-30"},
        "valuation": {"price": 100, "pe_ttm": 25, "pb": 5, "market_cap": 5000},
        "expectations": {"yoy_revenue": 0.1, "yoy_profit": 0.12},
        "risks": ["需求不及预期"], "gaps": []}
r = run_deep_dive("600519.SH", lambda c: full, store=con)
secs = {s["section"]: s["status"] for s in r["sections"]}
check("A1 六阶段全 ok + note complete",
      len(r["sections"]) == 6 and all(v == "ok" for v in secs.values())
      and N._get_note(con, r["note_id"])["status"] == "complete",
      {"secs": secs, "note": r["note_id"]})

body = N._get_note(con, r["note_id"])["body"]
check("A1b 正文带 [E#]/[C#]", "[E" in body and "[C" in body, body)
check("A4 正文数字可回查", N.verify_report(con, r["note_id"], body)["ok"],
      N.verify_report(con, r["note_id"], body))

mini = {"profile": {"name": "测试公司", "industry": "白酒"}}
r2 = run_deep_dive("600519.SH", lambda c: mini, store=con)
secs2 = {s["section"]: s["status"] for s in r2["sections"]}
check("A2 缺数据 ⇒ gap 且 gaps 非空、不补零",
      secs2["财务"] == "gap" and secs2["估值"] == "gap" and r2["gaps"]
      and N._get_note(con, r2["note_id"])["status"] == "incomplete",
      {"secs": secs2, "gaps": r2["gaps"][:3]})

conflict = dict(full, valuation=dict(full["valuation"], pe_ttm=12))
r3 = run_deep_dive("600519.SH", lambda c: conflict, store=con)
vsec = [s for s in r3["sections"] if s["section"] == "估值"][0]
check("A3 PE 冲突报出", any("PE 口径冲突" in g for g in vsec["gaps"]), vsec["gaps"])

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_deep_dive.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

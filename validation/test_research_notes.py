# -*- coding: utf-8 -*-
r"""validation/test_research_notes.py — ★2026-11-30 P0-1：研报库/证据台账

断言
----
  A1 note + evidence(E1) + calc(C1) 编号递增；export 含证据/计算表
  A2 verify_report：数字带 [C1]/[E1] ⇒ ok；裸数字 ⇒ 列 uncited；`〔未核实〕` 豁免；日期不误报
  A3 search 命中标题/正文；非法 kind/status/空 title 报错
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_research_notes.py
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


print("== 2026-11-30 研报证据台账组 ==")
from research import notes as N                                  # noqa: E402

con = N.connect(Path(tempfile.mkdtemp(prefix="rn_")) / "r.db")
N.init(con)
nid = N.create_note(con, "贵州茅台 深度", code="600519.SH", thesis="高端白酒龙头")
e1 = N.add_evidence(con, nid, source="2026Q3 财报", quote="营收 1000 亿", asof="2026-10-30")
c1 = N.add_calc(con, nid, "净利率 = 净利润/营收", {"net_profit": 200, "revenue": 1000}, 0.2, "")
check("A1 E1/C1 编号 + export 表", e1 == "E1" and c1 == "C1"
      and "| E1 |" in N.export_markdown(con, nid) and "| C1 |" in N.export_markdown(con, nid),
      (e1, c1))

r1 = N.verify_report(con, nid, "净利率 20% [C1]，营收 1000 亿 [E1]。")
r2 = N.verify_report(con, nid, "净利率 20%，营收 1000 亿。")
r3 = N.verify_report(con, nid, "净利率 20%〔未核实〕。")
r4 = N.verify_report(con, nid, "报告日 2026-10-30 [E1]。")
check("A2 引用通过 / 裸数字被列 / 未核实豁免 / 日期不误报",
      r1["ok"] and not r2["ok"] and r2["n_uncited"] >= 2 and r3["ok"] and r4["ok"],
      {"r1": r1, "r2": r2, "r3": r3, "r4": r4})

check("A3 search 命中", [x["id"] for x in N.search(con, "茅台")] == [nid])
bad = 0
for fn in (lambda: N.create_note(con, ""),
           lambda: N.add_evidence(con, nid, "x", kind="bogus"),
           lambda: N.set_status(con, nid, "bogus")):
    try:
        fn(); bad += 1
    except (ValueError, KeyError):
        pass
check("A3b 非法 title/kind/status 报错", bad == 0)

x1 = N.add_conflict(con, nid, "PE", "源A", 25.0, "源B", 30.0)
cf = N.conflicts_of(con, nid)
check("A5 来源冲突 X1 + delta + 导出表",
      x1 == "X1" and cf[0]["delta"] == 5.0 and "## 来源冲突" in N.export_markdown(con, nid),
      {"id": x1, "delta": cf[0]["delta"]})

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_research_notes.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

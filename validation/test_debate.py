# -*- coding: utf-8 -*-
r"""validation/test_debate.py — ★2026-11-30 P0-3：多空辩论与裁决

断言
----
  A1 多方 2 条 disclosed vs 空方 0 ⇒ bull；空方 2 条 disclosed vs 多方 1 条 inference ⇒ bear
  A2 双方接近（3 vs 2）⇒ contested；双方全 unverified ⇒ insufficient
  A3 无证据 ⇒ insufficient；unresolved 保留未核实条目
  A4 落 note 时正文带 [C1]；非法 tier 报错
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_debate.py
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


print("== 2026-11-30 多空辩论组 ==")
from research.debate import debate                                # noqa: E402
from research import notes as N                                   # noqa: E402

bull2 = [{"claim": "订单增长", "tier": "disclosed", "evidence": "公告"},
         {"claim": "毛利率提升", "tier": "disclosed", "evidence": "财报"}]
r1 = debate("600519.SH", bull2, [])
check("A1 多方 2 disclosed vs 0 ⇒ bull", r1["verdict"] == "bull" and r1["bull_score"] == 6, r1)

r2 = debate("600519.SH", [{"claim": "低位", "tier": "inference"}],
            [{"claim": "库存高", "tier": "disclosed"}, {"claim": "需求弱", "tier": "disclosed"}])
check("A1b 空方 6 vs 多方 2 ⇒ bear", r2["verdict"] == "bear", r2)

r3 = debate("600519.SH", [{"claim": "A", "tier": "disclosed"}],
            [{"claim": "C", "tier": "disclosed"}])
check("A2 3 vs 3 ⇒ contested", r3["verdict"] == "contested", r3)

r4 = debate("600519.SH", [{"claim": "传闻", "tier": "unverified"}],
            [{"claim": "传闻2", "tier": "unverified"}])
check("A2b 全 unverified ⇒ insufficient", r4["verdict"] == "insufficient", r4)

r5 = debate("600519.SH", [], [{"claim": "风险", "tier": "unverified"}])
check("A3 无有效证据 ⇒ insufficient + unresolved",
      r5["verdict"] == "insufficient" and r5["unresolved"] == ["风险"], r5)

con = N.connect(Path(tempfile.mkdtemp(prefix="db_")) / "r.db")
N.init(con)
r6 = debate("600519.SH", bull2, [], store=con)
note = N._get_note(con, r6["note_id"])
check("A4 落 note 带 [C1]", "[C1]" in note["body"], note["body"])

bad = 0
try:
    debate("x", [{"claim": "a", "tier": "bogus"}], [])
    bad += 1
except ValueError:
    pass
check("A4b 非法 tier 报错", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_debate.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

# -*- coding: utf-8 -*-
r"""validation/test_nl_rules.py — ★2026-11-30 P2-2：自然语言 → 回测规则（解析/追问，不执行）

断言
----
  A1 完整描述 ⇒ ma_cross + stop_loss + hold_days，ready=True
  A2 「RSI 低于」缺阈值 ⇒ missing + questions，ready=False（不猜默认值）
  A3 MACD ⇒ unsupported；空描述 ⇒ 追问买入条件
  A4 to_spec 只给 entry/exit，不执行回测
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_nl_rules.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-30 自然语言规则组 ==")
from research.nl_rules import parse_rule, to_spec                    # noqa: E402

p = parse_rule("5日均线上穿20日均线，止损8%，持有10天")
types = [x["type"] for x in p["rules"]]
check("A1 完整描述 ⇒ 三条规则", p["ok"] and types == ["ma_cross", "stop_loss", "hold_days"]
      and p["rules"][0]["fast"] == 5 and p["rules"][1]["pct"] == 0.08, p["rules"])

p2 = parse_rule("RSI 低于")
check("A2 RSI 缺阈值 ⇒ 追问", (not p2["ok"]) and "RSI 阈值" in p2["missing"]
      and p2["questions"], p2)

p3 = parse_rule("用 MACD 金叉买入")
check("A3 MACD ⇒ unsupported", "macd" in p3["unsupported"], p3["unsupported"])
p4 = parse_rule("随便买")
check("A3b 空描述 ⇒ 追问买入条件", "买入条件" in p4["missing"] and p4["questions"], p4)

spec = to_spec("突破20日新高，止损5%")
check("A4 to_spec 只给 entry/exit", spec["ready"] and spec["entry"][0]["type"] == "breakout"
      and spec["exit"][0]["pct"] == 0.05, spec)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_nl_rules.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

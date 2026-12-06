# -*- coding: utf-8 -*-
r"""validation/test_daily_review.py — ★2026-11-30 P1-1：结构化每日复盘

断言
----
  A1 全量 provider ⇒ 四块全 ok、status=complete、标签含宽度/涨停规则
  A2 缺 amount_yi ⇒ 市场状态 gap、gaps 非空、**不把缺口写成 0**
  A3 markdown 带日期/缺口；空 provider ⇒ 全部 gap 仍可输出（不崩）
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_daily_review.py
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


print("== 2026-11-30 每日复盘组 ==")
from research.daily_review import build_review                  # noqa: E402

full = {"up_count": 3200, "down_count": 1800, "amount_yi": 12000,
        "limit_up": 60, "limit_down": 5, "seal_rate": 0.8, "max_board": 5,
        "ret5": 0.02, "ret20": 0.05, "inflow_top": ["白酒", "半导体"]}
r = build_review("2026-11-30", lambda d: full)
check("A1 四块 ok + complete + 标签规则",
      r["status"] == "complete" and all(s["status"] == "ok" for s in r["sections"])
      and any("宽度" in x for x in r["labels"]) and any("涨停" in x for x in r["labels"]),
      {"labels": r["labels"]})

part = dict(full)
part.pop("amount_yi")
r2 = build_review("2026-11-30", lambda d: part)
ms = [s for s in r2["sections"] if s["section"] == "市场状态"][0]
check("A2 缺 amount ⇒ gap 且不补零",
      ms["status"] == "gap" and r2["gaps"] and "amount_yi" in str(ms["missing"])
      and r2["status"] == "incomplete", {"missing": ms["missing"], "gaps": r2["gaps"]})

r3 = build_review("2026-11-30", lambda d: {})
check("A3 空 provider ⇒ 全 gap 可输出 + markdown 带日期",
      r3["ok_sections"] == 0 and "2026-11-30" in r3["markdown"]
      and "〔缺口〕" in r3["markdown"], r3["markdown"][:60])

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_daily_review.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

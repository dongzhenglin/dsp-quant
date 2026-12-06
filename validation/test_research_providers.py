# -*- coding: utf-8 -*-
r"""validation/test_research_providers.py — ★2026-11-30：研究模块生产 adapter

断言
----
  A1 `daily_provider('2026-11-27')`：涨跌家数/成交额/涨停/指数收益/行业流入齐全
  A2 `make_daily_review` 四块全 ok（complete）
  A3 `event_study_db('600519.SH', ['2026-10-31'])`：0~5 窗口 n>0
  A4 无行情的代码 ⇒ ValueError
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_research_providers.py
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


print("== 2026-11-30 研究数据 adapter 组 ==")
from research.providers import daily_provider, make_daily_review, event_study_db  # noqa: E402

p = daily_provider("2026-11-27")
need = ("up_count", "down_count", "amount_yi", "limit_up", "limit_down", "ret5", "ret20", "inflow_top")
check("A1 生产字段齐全", all(p.get(k) is not None for k in need),
      {k: p.get(k) for k in need})

r = make_daily_review("2026-11-27")
check("A2 每日复盘四块全 ok", r["status"] == "complete" and r["ok_sections"] == 4, r["gaps"])

e = event_study_db("600519.SH", ["2026-10-30"])
check("A3 事件回看 0~5 n>0", e["windows"]["0~5"]["n"] > 0, e["windows"])

bad = 0
try:
    event_study_db("999999.XX", ["2026-10-30"])
    bad += 1
except ValueError:
    pass
check("A4 无行情代码 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_research_providers.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

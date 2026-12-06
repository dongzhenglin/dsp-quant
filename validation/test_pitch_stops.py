# -*- coding: utf-8 -*-
r"""validation/test_pitch_stops.py — ★Pitch 时间止损/逻辑止损（2026-12-04）

背景：`stop_matrix_v2.json` 在本机不存在（实测 Test-Path=False）⇒ `portfolio.stop_plan_for`
原实现所有阈值为 null，UI 显示「—」、回撤/时间止损无法判。本组守：
  A 类型定制方案可回退（quality_gap 26 周/无硬止损、breakout 10%/4 周、reversal ATR3×）
  B 未知类型（turn_low 核心）不套 DEFAULT 7% 硬止损
  C 矩阵有值时优先矩阵（分包2 交付口径不被覆盖）
  D daily_signal 买入卡在审批前就带 stop_plan
  E 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_pitch_stops.py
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


print("== Pitch 时间止损/逻辑止损组 ==")
from risk.type_stop_rules import type_stop_plan                       # noqa: E402
from strategy.portfolio import stop_plan_for                          # noqa: E402
from report.daily_signal import _stop_plan                           # noqa: E402

q = type_stop_plan("quality_gap", 95)
check("A1 quality_gap 类型方案：无硬止损 + 26 周 + 逻辑规则",
      q.get("stop_loss_pct") is None and q.get("time_stop_weeks") == 26
      and bool(q.get("logic_fail_rules")), q.get("time_stop_weeks"))

sp = stop_plan_for("quality_gap", matrix={})
check("A2 矩阵缺失 → type_stop_rules 回退（quality_gap）",
      sp.get("time_stop_weeks") == 26 and sp.get("stop_loss_pct") is None
      and bool(sp.get("logic_fail_rules")) and "type_stop_rules" in sp.get("source", ""),
      sp.get("source"))

bp = stop_plan_for("breakout", matrix={})
check("A3 breakout：10% 硬止损 + 4 周 + pivot 8%",
      bp.get("stop_loss_pct") == 0.10 and bp.get("time_stop_weeks") == 4
      and bp.get("pivot_check_pct") == 0.08, bp.get("desc"))

tl = stop_plan_for("turn_low", matrix={})
check("A4 未知类型 turn_low 不套 DEFAULT 7% 硬止损",
      tl.get("stop_loss_pct") is None and tl.get("time_stop_weeks") is None, tl)

mx = stop_plan_for("quality_gap", matrix={"quality_gap": {
    "time_stop_weeks": 13, "stop_loss_pct": 0.05}})
check("A5 矩阵有值优先（不被回退覆盖）",
      mx.get("time_stop_weeks") == 13 and mx.get("stop_loss_pct") == 0.05
      and bool(mx.get("logic_fail_rules")), mx)

d = _stop_plan("quality_gap", 95)
check("B1 daily_signal 卡片带 time/logic stop",
      d.get("time_stop_weeks") == 26 and bool(d.get("logic_fail_rules")))
check("B2 daily_signal 对 turn_low 不套默认止损", _stop_plan("turn_low") == {})
check("B3 daily_signal breakout 10%/4 周",
      _stop_plan("breakout", 90).get("stop_loss_pct") == 0.10
      and _stop_plan("breakout", 90).get("time_stop_weeks") == 4)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记进 validation/README.md", "test_pitch_stops.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

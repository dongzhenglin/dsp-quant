# -*- coding: utf-8 -*-
r"""validation/test_position_sizing.py — ★2026-11-28 P0-2：ATR 风险预算仓位

断言
----
  A1 ATR 翻倍 ⇒ 数量减半（1e6 / 1% / ATR 1→2 / 价 10 / 2×ATR）
  A2 权重上限截断（价 1000、max_weight 10% ⇒ 100 股）+ 手数取整
  A3 波动率目标仓位（目标 10% / 资产 20% ⇒ 半仓权重）
  A4 非法输入 ⇒ 0
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_position_sizing.py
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


print("== 2026-11-28 仓位规模组 ==")
from risk.position_sizing import atr_size, vol_target_size   # noqa: E402

q1 = atr_size(1_000_000, 0.01, 1.0, 10.0)
q2 = atr_size(1_000_000, 0.01, 2.0, 10.0)
check("A1 ATR 翻倍 ⇒ 数量减半", q1 == 5000 and q2 == 2500, (q1, q2))

q3 = atr_size(1_000_000, 0.01, 1.0, 1000.0)
check("A2 权重上限 + 手数取整", q3 == 100, q3)

q4 = vol_target_size(1_000_000, 0.10, 0.20, 10.0, max_weight=0.5)
check("A3 波动率目标（半仓权重）", q4 == 50000, q4)

bad = 0
for args in ((0, 0.01, 1, 10), (1e6, 0, 1, 10), (1e6, 0.01, 0, 10), (1e6, 0.01, 1, 0)):
    if atr_size(*args) != 0:
        bad += 1
check("A4 非法输入 ⇒ 0", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_position_sizing.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

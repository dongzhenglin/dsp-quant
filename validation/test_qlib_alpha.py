# -*- coding: utf-8 -*-
r"""validation/test_qlib_alpha.py — ★2026-11-28 P2：Alpha158 子集因子

断言
----
  A1 KMID/ROC5 与公式逐值一致
  A2 只用 ≤t 数据：把 t 之后的价格改掉，t 行因子不变
  A3 输出列齐全（>=20 个）且无未来 shift
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_qlib_alpha.py
"""
import io
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 Alpha158 子集组 ==")
from models.qlib_alpha import alpha158_subset                     # noqa: E402

rng = np.random.default_rng(9)
idx = pd.bdate_range("2025-01-01", periods=90)
c = 100 * np.cumprod(1 + rng.normal(0, 0.01, 90))
bars = pd.DataFrame({"open": c * (1 + rng.normal(0, 0.002, 90)),
                     "high": c * 1.01, "low": c * 0.99, "close": c,
                     "volume": rng.integers(1000, 5000, 90)}, index=idx)
a = alpha158_subset(bars)
i = 60
check("A1 KMID/ROC5 公式",
      abs(a.loc[idx[i], "KMID"] - (bars["close"].iloc[i] - bars["open"].iloc[i]) / bars["open"].iloc[i]) < 1e-12
      and abs(a.loc[idx[i], "ROC5"] - (c[i] / c[i - 5] - 1)) < 1e-12)

b2 = bars.copy()
b2.iloc[i + 1:, :] = 1e9
a2 = alpha158_subset(b2)
check("A2 只用 ≤t 数据（改未来不影响 t 行）",
      all(abs(a.loc[idx[i], k] - a2.loc[idx[i], k]) < 1e-9 for k in a.columns))

check("A3 列数 >= 20", len(a.columns) >= 20, list(a.columns))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_qlib_alpha.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

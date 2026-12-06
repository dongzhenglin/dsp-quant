# -*- coding: utf-8 -*-
r"""validation/test_event_study.py — ★2026-11-30 P1-2：事件回看（多窗口超额）

断言
----
  A1 事件后每日 +1% 超额 ⇒ 0~1≈1%、0~5≈5%；事件前窗口≈0
  A2 事件日无行情 ⇒ skipped 记录、不参与统计
  A3 空事件 ⇒ 全窗口 n=0、mean=None（不编造 0）
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_event_study.py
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


print("== 2026-11-30 事件回看组 ==")
from research.event_study import event_study                    # noqa: E402

dates = pd.bdate_range("2026-01-01", periods=60).strftime("%Y-%m-%d").tolist()
idx = np.array([100 * (1.001 ** i) for i in range(60)])
ev_i = 30
stock = idx.copy()
for i in range(ev_i, 60):
    stock[i] = idx[i] * (1 + 0.01 * (i - ev_i))
bars = pd.DataFrame({"date": dates, "close": stock})
index = pd.Series(idx, index=dates)
r = event_study([dates[ev_i]], bars, index)
w = r["windows"]
check("A1 0~1≈1% / 0~5≈5% / 前5日≈0",
      abs(w["0~1"]["mean"] - 0.01) < 0.002 and abs(w["0~5"]["mean"] - 0.05) < 0.005
      and abs(w["-5~-1"]["mean"]) < 1e-9, w)

r2 = event_study(["2026-13-01", dates[ev_i]], bars, index)
check("A2 事件日无行情 ⇒ skipped", len(r2["skipped"]) == 1
      and r2["skipped"][0]["event"] == "2026-13-01", r2["skipped"])

r3 = event_study([], bars, index)
check("A3 空事件 ⇒ n=0/mean=None", all(v["n"] == 0 and v["mean"] is None
                                  for v in r3["windows"].values()), r3["windows"])

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_event_study.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

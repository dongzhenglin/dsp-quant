# -*- coding: utf-8 -*-
r"""validation/test_leak_audit.py — ★2026-11-27 P0-3：运行时前视/泄漏审计（滞后重放/截断重算/IC）

为什么有这一组
--------------
本仓静态守卫多，但缺通用"运行时"泄漏审计。`validation/leak_audit.py` 提供三件套：
A 滞后重放（同日 vs 滞后 1 日 Sharpe）、B 截断重算（只用 <= as_of 的数据）、C IC 审计
（IC_same 异常高 ⇒ 前视）。本组用**合成泄漏/正确**两类样本做双向反证。

断言
----
  A1 同日收益当信号 ⇒ SUSPECT；滞后一日信号 ⇒ OK
  A2 IC 审计：同日信号 ⇒ LEAK；滞后信号 ⇒ OK
  A3 截断审计：只用截至当日数据 ⇒ OK；偷看全量末日 ⇒ LEAK（且逐日都报）
  A4 输入过短 ⇒ 抛 ValueError（不静默返回 OK）
  B1 接线：三个函数都在，且被本组直接调用
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_leak_audit.py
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


print("== 2026-11-27 泄漏审计组 ==")
from validation import leak_audit as L                         # noqa: E402

rng = np.random.default_rng(21)
idx = pd.bdate_range("2023-01-02", periods=260)
ret = pd.DataFrame(rng.normal(0.0004, 0.011, (260, 4)), index=idx, columns=list("WXYZ"))

d1 = L.lagged_replay(ret, ret)
d2 = L.lagged_replay(ret, ret.shift(1))
check("A1 同日信号 ⇒ SUSPECT；滞后信号 ⇒ OK",
      d1["verdict"] == "SUSPECT" and d2["verdict"] == "OK",
      {"same": d1["verdict"], "lagged": d2["verdict"]})

ic1 = L.signal_ic_audit(ret, ret)
ic2 = L.signal_ic_audit(ret.shift(1), ret)
check("A2 IC 审计：同日 ⇒ LEAK；滞后 ⇒ OK",
      ic1["verdict"] == "LEAK" and ic2["verdict"] == "OK",
      {"leak": ic1, "ok": ic2})

full = ret.copy()


def build(d):
    return full.loc[:d].iloc[-1]


def peek(d):
    return full.iloc[-1]


dates = idx[::30]
t1 = L.truncation_audit(build, dates, full_fn=build)
t2 = L.truncation_audit(build, dates, full_fn=peek)
check("A3 截断审计：正确 ⇒ OK；偷看末日 ⇒ LEAK（逐日）",
      t1["verdict"] == "OK" and t2["verdict"] == "LEAK"
      and len(t2["mismatch_dates"]) == len(dates),
      {"ok_mismatch": len(t1["mismatch_dates"]), "leak": len(t2["mismatch_dates"]),
       "n_dates": len(dates)})

short = pd.DataFrame(rng.normal(0, 0.01, (2, 3)), columns=list("ABC"))
try:
    L.lagged_replay(short, short)
    ok4 = False
except ValueError:
    ok4 = True
check("A4 输入过短 ⇒ ValueError", ok4)

src = io.open(BASE / "validation" / "leak_audit.py", encoding="utf-8").read()
check("B1 三个审计函数齐备",
      all(k in src for k in ("def lagged_replay(", "def truncation_audit(", "def signal_ic_audit(")))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_leak_audit.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

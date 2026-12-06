# -*- coding: utf-8 -*-
r"""validation/test_metrics.py — ★2026-11-27 P1-3：回测指标扩展（VaR/CVaR/Ulcer/Omega/偏度峰度/IR/beta）

为什么有这一组
--------------
`bt_report.compute_metrics` 原先只有 total/annual/maxDD/vol/Sharpe/Sortino/Calmar/胜率；
awesome-quant 的 `empyrical` / `fincore`（150+ 指标）提示补**尾部与路径**指标。
本组用**手工可复算的合成序列**逐值对拍，防止指标公式写错却"看起来正常"。

断言
----
  A1 固定序列：var_95 / cvar_95 / ulcer / omega / gain_to_pain / tail_ratio / skew / kurtosis 与手算一致
  A2 VaR/CVaR 的方向：亏损序列下为正数（正数=损失）
  A3 带基准：r = 2·b + 常数 ⇒ beta≈2、alpha≈0、TE/IR 有限
  A4 既有键不回归：total/annual/sharpe/sortino/calmar/win_rate 仍在且有限
  B1 接线：compute_metrics 有 benchmark 参数；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_metrics.py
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


print("== 2026-11-27 指标扩展组 ==")
from backtest.bt_report import compute_metrics                   # noqa: E402

idx = pd.bdate_range("2024-01-01", periods=200)
vals = np.array([0.01, -0.02, 0.03, 0.005, -0.015] * 40)
r = pd.Series(vals, index=idx)
m = compute_metrics(r)

# ---- 手工复算（独立实现，不用被测函数）----
q05 = np.quantile(vals, 0.05)
tail = vals[vals <= q05]
exp_var = -q05
exp_cvar = -tail.mean()
eq = np.cumprod(1 + vals)
dd = eq / np.maximum.accumulate(eq) - 1
exp_ulcer = float(np.sqrt(np.mean(dd ** 2)))
pos, neg = vals[vals > 0].sum(), vals[vals < 0].sum()
exp_omega = pos / abs(neg)
exp_tail = abs(np.quantile(vals, 0.95)) / abs(q05)
exp_skew = pd.Series(vals).skew()
exp_kurt = pd.Series(vals).kurtosis()

check("A1 VaR95 与手算一致", abs(m["var_95"] - exp_var) < 1e-12,
      {"got": m["var_95"], "expect": exp_var})
check("A1 CVaR95 与手算一致", abs(m["cvar_95"] - exp_cvar) < 1e-12,
      {"got": m["cvar_95"], "expect": exp_cvar})
check("A1 Ulcer 与手算一致", abs(m["ulcer_index"] - exp_ulcer) < 1e-12,
      {"got": m["ulcer_index"], "expect": exp_ulcer})
check("A1 Omega / Gain-to-Pain 与手算一致",
      abs(m["omega"] - exp_omega) < 1e-12 and abs(m["gain_to_pain"] - exp_omega) < 1e-12,
      {"got": m["omega"], "expect": exp_omega})
check("A1 Tail ratio 与手算一致", abs(m["tail_ratio"] - exp_tail) < 1e-12,
      {"got": m["tail_ratio"], "expect": exp_tail})
check("A1 偏度/峰度与 pandas 一致",
      abs(m["skew"] - exp_skew) < 1e-12 and abs(m["kurtosis"] - exp_kurt) < 1e-12)

check("A2 亏损序列 VaR/CVaR 为正（正数=损失）", m["var_95"] > 0 and m["cvar_95"] > 0,
      {"var": m["var_95"], "cvar": m["cvar_95"]})

rng = np.random.default_rng(9)
b = pd.Series(rng.normal(0.0003, 0.008, 300), index=pd.bdate_range("2024-01-01", periods=300))
r2 = pd.Series(2.0 * b.values, index=b.index)
m2 = compute_metrics(r2, benchmark=b)
check("A3 带基准 r=2b ⇒ beta≈2 / alpha≈0 / TE·IR 有限",
      abs(m2["beta"] - 2.0) < 1e-9 and abs(m2["alpha_annual"]) < 1e-9
      and np.isfinite(m2["tracking_error"]) and np.isfinite(m2["information_ratio"]),
      {"beta": m2["beta"], "alpha": m2["alpha_annual"], "TE": m2["tracking_error"]})

need = ("total_return", "annual_return", "max_drawdown", "volatility", "sharpe",
        "sortino", "calmar", "win_rate", "n_days", "monthly_win_rate")
check("A4 既有键不回归且有限", all(k in m for k in need) and all(np.isfinite(m[k]) for k in need),
      [k for k in need if k not in m])

src = io.open(BASE / "backtest" / "bt_report.py", encoding="utf-8").read()
check("B1 compute_metrics 支持 benchmark 参数", "def compute_metrics(returns: pd.Series, benchmark: pd.Series = None)" in src)
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_metrics.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

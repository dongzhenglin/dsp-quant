# -*- coding: utf-8 -*-
r"""validation/test_optimizer.py — ★2026-11-27 P0-2：组合权重优化（风险平价/最小方差/max-Sharpe/最小 CVaR）

为什么有这一组
--------------
本仓原先只有「Top-N 等权 + 规则权重」与 `portfolio_builder` 的子集穷举（C(15,8)=6,435），
全仓 grep `efficient_frontier|max_sharpe|risk_parity|cvxpy|PyPortfolioOpt|skfolio` = 0。
`risk/optimizer.py` 补上权重层（先离线对照，不改生产策略）。

断言
----
  A1 对角协方差 ⇒ 风险平价 = 1/σ 归一，且风险贡献相等（max-min < 1e-6）
  A2 对角协方差 ⇒ 最小方差 = 1/σ² 归一
  A3 对角协方差 ⇒ max-Sharpe = (μ/σ²) 归一（切点组合闭式解）
  A4 最小 CVaR 的「最差 5% 均收益」必须 ≥ 等权；权重和=1 且在界内
  A5 w_max 约束生效（无权重越界）
  A6 Ledoit-Wolf 协方差对称正定
  A7 有效前沿：收益单调不降、波动率非负
  B1 接线：`risk/optimizer.py` 存在且 **未** 被生产策略直接 import（保持"离线建议"定位）
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_optimizer.py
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


print("== 2026-11-27 组合权重优化组 ==")
from risk import optimizer as O                                 # noqa: E402

vols = np.array([0.20, 0.30, 0.40])
cov = np.diag(vols ** 2)
w_rp = O.risk_parity(cov)
exp_rp = (1.0 / vols) / (1.0 / vols).sum()
rc = w_rp * (cov @ w_rp)
check("A1 风险平价 = 1/σ 归一且风险贡献相等",
      np.allclose(w_rp, exp_rp, atol=1e-6) and float(rc.max() - rc.min()) < 1e-6,
      {"w": np.round(w_rp, 6).tolist(), "rc": np.round(rc / rc.sum(), 8).tolist()})

w_mv = O.min_variance(cov)
exp_mv = (1.0 / vols ** 2) / (1.0 / vols ** 2).sum()
check("A2 最小方差 = 1/σ² 归一", np.allclose(w_mv, exp_mv, atol=1e-6),
      np.round(w_mv, 6).tolist())

mu = np.array([0.08, 0.12, 0.16])
w_ms = O.max_sharpe(mu, cov)
exp_ms = (mu / vols ** 2) / (mu / vols ** 2).sum()
check("A3 max-Sharpe = (μ/σ²) 归一（切点组合）", np.allclose(w_ms, exp_ms, atol=2e-4),
      {"got": np.round(w_ms, 6).tolist(), "expect": np.round(exp_ms, 6).tolist()})

rng = np.random.default_rng(5)
R = rng.normal(0.0005, 0.01, size=(600, 3))
R[:, 2] -= np.where(rng.random(600) < 0.05, 0.06, 0.0)
w_cv = O.min_cvar(R, alpha=0.95)
cvar = lambda w: float(np.sort(R @ w)[:30].mean())
check("A4 最小 CVaR ≥ 等权（最差 5% 均收益）且权重合法",
      cvar(w_cv) >= cvar(np.full(3, 1 / 3)) - 1e-12
      and abs(w_cv.sum() - 1) < 1e-6 and (w_cv >= -1e-9).all(),
      {"opt": round(cvar(w_cv), 6), "eq": round(cvar(np.full(3, 1 / 3)), 6),
       "w": np.round(w_cv, 4).tolist()})

w_cap = O.max_sharpe(mu, cov, w_max=0.5)
check("A5 w_max=0.5 约束生效（无越界且和=1）",
      (w_cap <= 0.5 + 1e-9).all() and abs(w_cap.sum() - 1) < 1e-6,
      np.round(w_cap, 6).tolist())

S_lw = O.cov_ledoit_wolf(R)
check("A6 Ledoit-Wolf 协方差对称正定",
      np.allclose(S_lw, S_lw.T) and np.all(np.linalg.eigvalsh(S_lw) > 0))

fr = O.efficient_frontier(mu, cov, n_points=8)
rets = fr["returns"]
check("A7 有效前沿点数 ≥ 2、收益单调不降、波动非负",
      len(rets) >= 2 and all(b >= a - 1e-9 for a, b in zip(rets, rets[1:]))
      and all(v >= 0 for v in fr["vols"]),
      {"n": len(rets), "rets": [round(r, 4) for r in rets]})

src = io.open(BASE / "risk" / "optimizer.py", encoding="utf-8").read()
prod = [p for p in (BASE / "strategy").glob("*.py")
        if "risk.optimizer" in p.read_text(encoding="utf-8", errors="ignore")]
check("B1 接线：optimizer 存在且未被生产策略直接 import（离线建议定位）",
      "def risk_parity(" in src and "def min_cvar(" in src and not prod,
      {"prod_imports": [p.name for p in prod]})

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_optimizer.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

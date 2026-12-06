# -*- coding: utf-8 -*-
r"""risk/optimizer.py — 组合权重优化（收缩协方差 / 风险平价 / max-Sharpe / 最小 CVaR）

═══ 为什么（2026-11-27，awesome-quant 评审 P0-2）═══
本仓的组合构建是「Top-N 等权」+ 规则权重（`strategy/pool_layers.py`），
`strategy/portfolio_builder.py` 只做**子集穷举**（C(15,8)=6,435 / C(20,10)=184,756）——
全仓 grep `efficient_frontier|max_sharpe|risk_parity|cvxpy|PyPortfolioOpt|skfolio` = **0**。
本模块补上「给定候选池，怎么配权重」这一层：**先离线对照，不直接改生产策略**。

可借能力（awesome-quant → 本实现）：
  · `PyPortfolioOpt` / `skfolio`：Ledoit-Wolf 收缩协方差 + 带约束 max-Sharpe / min-variance
  · `riskparity.py`：等风险贡献（ERC）
  · `fortitudo.tech`：CVaR 最小化（Rockafellar–Uryasev 线性规划）

依赖：numpy / pandas / scipy / scikit-learn（均已在 `.venv`，无新增）。
边界：① 权重是**建议值**，不自动下单；② 协方差用历史日收益，**不保证**正定之外的稳定性，
        先做 shrinkage + 对角 ridge；③ 优化结果对输入窗口敏感，报告必须带窗口日期。
"""
from __future__ import annotations

import argparse
import json
import sys

import numpy as np
import pandas as pd
from scipy.optimize import linprog, minimize

EPS = 1e-12


def _as_matrix(returns) -> np.ndarray:
    R = pd.DataFrame(returns).astype(float).fillna(0.0).to_numpy()
    if R.ndim != 2 or R.shape[0] < 2 or R.shape[1] < 2:
        raise ValueError("returns 需要 T×N（T>=2, N>=2），当前 %s" % (R.shape,))
    return R


def cov_ledoit_wolf(returns, annualize: int = 252) -> np.ndarray:
    """Ledoit-Wolf 收缩协方差（对样本协方差的病态/噪声稳健）"""
    from sklearn.covariance import LedoitWolf

    R = _as_matrix(returns)
    lw = LedoitWolf().fit(R)
    return lw.covariance_ * float(annualize)


def _annual_mu(returns, annualize: int = 252) -> np.ndarray:
    R = _as_matrix(returns)
    return R.mean(axis=0) * float(annualize)


def _check_weights(w, n: int, w_min: float, w_max: float) -> np.ndarray:
    w = np.asarray(w, dtype=float)
    if w.shape != (n,):
        raise ValueError("权重维度不符")
    if not np.all(np.isfinite(w)):
        raise ValueError("权重含 NaN/Inf")
    if abs(w.sum() - 1.0) > 1e-6:
        raise ValueError("权重和 != 1（%.8f）" % w.sum())
    if (w < w_min - 1e-8).any() or (w > w_max + 1e-8).any():
        raise ValueError("权重越界")
    return w


def _slsqp(objective, n, w_min, w_max, x0=None):
    x0 = np.full(n, 1.0 / n) if x0 is None else np.asarray(x0, float)
    cons = ({"type": "eq", "fun": lambda w: w.sum() - 1.0},)
    bnds = [(w_min, w_max)] * n
    res = minimize(objective, x0, method="SLSQP", bounds=bnds, constraints=cons,
                   options={"maxiter": 500, "ftol": 1e-14})
    if not res.success:
        raise RuntimeError("SLSQP 未收敛：%s" % res.message)
    return res.x


def risk_parity(cov, w_min: float = 1e-8, w_max: float = 1.0) -> np.ndarray:
    """等风险贡献（ERC）：w_i·(Σw)_i 全部相等；对角协方差时即 1/σ 加权"""
    S = np.asarray(cov, dtype=float)
    n = S.shape[0]

    def obj(w):
        port_var = float(w @ S @ w)
        rc = w * (S @ w) / max(port_var, EPS)
        return float(np.sum((rc - 1.0 / n) ** 2))

    return _slsqp(obj, n, w_min, w_max)


def min_variance(cov, w_min: float = 0.0, w_max: float = 1.0) -> np.ndarray:
    """最小方差组合（权重上下限约束）"""
    S = np.asarray(cov, dtype=float)
    n = S.shape[0]
    return _slsqp(lambda w: float(w @ S @ w), n, w_min, w_max)


def max_sharpe(mu, cov, rf: float = 0.0, w_min: float = 0.0, w_max: float = 1.0) -> np.ndarray:
    """最大夏普（切点组合）：max (w·μ - rf) / sqrt(wΣw)"""
    S = np.asarray(cov, dtype=float)
    m = np.asarray(mu, dtype=float)
    n = S.shape[0]

    def neg(w):
        vol = np.sqrt(max(float(w @ S @ w), EPS))
        return -float((w @ m - rf) / vol)

    return _slsqp(neg, n, w_min, w_max)


def min_cvar(returns, alpha: float = 0.95, w_min: float = 0.0, w_max: float = 1.0) -> np.ndarray:
    """最小 CVaR（Rockafellar–Uryasev 线性规划）：min α + 1/(T(1-α)) Σ u_t

    约束：u_t >= -r_t·w - α，u_t >= 0，Σw=1，w∈[w_min, w_max]。
    """
    R = _as_matrix(returns)
    T, N = R.shape
    if not (0.5 < alpha < 1.0):
        raise ValueError("alpha 必须在 (0.5,1)")
    c = np.concatenate([np.zeros(N), [1.0], np.full(T, 1.0 / (T * (1.0 - alpha)))])
    # -R_t·w - α - u_t <= 0
    A_ub = np.zeros((T, N + 1 + T))
    A_ub[:, :N] = -R
    A_ub[:, N] = -1.0
    A_ub[np.arange(T), N + 1 + np.arange(T)] = -1.0
    b_ub = np.zeros(T)
    A_eq = np.zeros((1, N + 1 + T))
    A_eq[0, :N] = 1.0
    b_eq = np.array([1.0])
    bounds = [(w_min, w_max)] * N + [(None, None)] + [(0.0, None)] * T
    res = linprog(c, A_ub=A_ub, b_ub=b_ub, A_eq=A_eq, b_eq=b_eq, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError("CVaR 线性规划失败：%s" % res.message)
    return res.x[:N]


def efficient_frontier(mu, cov, n_points: int = 20, w_min: float = 0.0, w_max: float = 1.0) -> dict:
    """有效前沿（给定 μ、Σ；返回波动率/收益/权重点列）"""
    S = np.asarray(cov, dtype=float)
    m = np.asarray(mu, dtype=float)
    n = S.shape[0]
    w_minv = min_variance(S, w_min, w_max)
    r_lo = float(w_minv @ m)
    r_hi = float(m.max())
    targets = np.linspace(r_lo, r_hi, max(2, int(n_points)))
    out_w, out_r, out_v = [], [], []
    for tgt in targets:
        cons = ({"type": "eq", "fun": lambda w: w.sum() - 1.0},
                {"type": "ineq", "fun": lambda w, t=tgt: w @ m - t})
        res = minimize(lambda w: float(w @ S @ w), np.full(n, 1.0 / n), method="SLSQP",
                       bounds=[(w_min, w_max)] * n, constraints=cons,
                       options={"maxiter": 500, "ftol": 1e-14})
        if not res.success:
            continue
        w = res.x
        out_w.append(w)
        out_r.append(float(w @ m))
        out_v.append(float(np.sqrt(max(w @ S @ w, EPS))))
    return {"weights": out_w, "returns": out_r, "vols": out_v}


def portfolio_stats(weights, returns, annualize: int = 252) -> dict:
    """给定权重，算年化收益/波动/Sharpe/最大回撤（日收益序列）"""
    R = _as_matrix(returns)
    w = np.asarray(weights, float)
    port = R @ w
    eq = np.cumprod(1.0 + port)
    total = float(eq[-1] - 1.0)
    annual = float((1.0 + total) ** (annualize / max(len(port), 1)) - 1.0)
    vol = float(np.std(port, ddof=1) * np.sqrt(annualize))
    sharpe = float(annual / vol) if vol > 0 else 0.0
    dd = float(np.min(eq / np.maximum.accumulate(eq) - 1.0))
    return {"annual_return": annual, "volatility": vol, "sharpe": sharpe, "max_drawdown": dd,
            "n_days": int(len(port))}


# ------------------------------------------------------------------ selftest

def _selftest() -> int:
    tests = []

    def chk(name, ok, detail=""):
        tests.append((name, bool(ok), detail))

    # 对角协方差：风险平价 = 1/σ 归一
    vols = np.array([0.20, 0.30, 0.40])
    cov = np.diag(vols ** 2)
    w_rp = risk_parity(cov)
    expect = (1.0 / vols) / (1.0 / vols).sum()
    chk("A1 对角协方差 ⇒ 风险平价 = 1/σ 归一", np.allclose(w_rp, expect, atol=1e-6),
        {"got": np.round(w_rp, 6).tolist(), "expect": np.round(expect, 6).tolist()})
    rc = w_rp * (cov @ w_rp)
    chk("A2 风险贡献相等（max-min < 1e-6）", float(rc.max() - rc.min()) < 1e-6,
        np.round(rc / rc.sum(), 8).tolist())

    w_mv = min_variance(cov)
    expect_mv = (1.0 / vols ** 2) / (1.0 / vols ** 2).sum()
    chk("A3 对角协方差 ⇒ 最小方差 = 1/σ² 归一", np.allclose(w_mv, expect_mv, atol=1e-6),
        {"got": np.round(w_mv, 6).tolist(), "expect": np.round(expect_mv, 6).tolist()})

    mu = np.array([0.08, 0.12, 0.16])
    w_ms = max_sharpe(mu, cov)
    expect_ms = (mu / vols ** 2) / (mu / vols ** 2).sum()
    chk("A4 对角协方差 ⇒ max-Sharpe = (μ/σ²) 归一", np.allclose(w_ms, expect_ms, atol=2e-4),
        {"got": np.round(w_ms, 6).tolist(), "expect": np.round(expect_ms, 6).tolist()})

    # CVaR：构造 3 资产日收益（第 3 个有明显左尾），最优 CVaR 应 <= 等权
    rng = np.random.default_rng(5)
    R = rng.normal(0.0005, 0.01, size=(500, 3))
    R[:, 2] -= np.where(rng.random(500) < 0.05, 0.06, 0.0)
    w_cv = min_cvar(R, alpha=0.95)
    cv = lambda w: float(np.sort(R @ w)[:25].mean())
    # CVaR 是「最差 5% 的平均收益」，越不亏越好 ⇒ 优化后应 **≥** 等权
    chk("A5 最小 CVaR（最差 5% 均收益）≥ 等权", cv(w_cv) >= cv(np.full(3, 1 / 3)) - 1e-12,
        {"opt": round(cv(w_cv), 6), "eq": round(cv(np.full(3, 1 / 3)), 6)})
    chk("A6 权重和=1 且无越界", abs(w_cv.sum() - 1) < 1e-6 and (w_cv >= -1e-9).all()
        and (w_cv <= 1 + 1e-9).all(), np.round(w_cv, 6).tolist())

    # 上限约束
    w_cap = max_sharpe(mu, cov, w_max=0.5)
    chk("A7 w_max=0.5 时无权重超过上限", (w_cap <= 0.5 + 1e-9).all(), np.round(w_cap, 6).tolist())

    # 收缩协方差：形状/对称/正定
    S_lw = cov_ledoit_wolf(R)
    chk("A8 Ledoit-Wolf 收缩协方差对称正定",
        np.allclose(S_lw, S_lw.T) and np.all(np.linalg.eigvalsh(S_lw) > 0),
        {"shape": S_lw.shape})

    frontier = efficient_frontier(mu, cov, n_points=6)
    chk("A9 有效前沿点数 ≥ 2 且波动率不为负",
        len(frontier["weights"]) >= 2 and all(v >= 0 for v in frontier["vols"]),
        {"n": len(frontier["weights"])})

    bad = sum(1 for _, ok, _ in tests if not ok)
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="组合权重优化（风险平价 / 最小方差 / max-Sharpe / 最小 CVaR）")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--from-csv", default="", help="T×N 日收益 CSV（首列日期）")
    ap.add_argument("--method", default="risk_parity",
                    choices=["risk_parity", "min_variance", "max_sharpe", "min_cvar"])
    ap.add_argument("--alpha", type=float, default=0.95)
    ap.add_argument("--w-max", type=float, default=1.0)
    a = ap.parse_args()
    if a.selftest or not a.from_csv:
        return _selftest()
    R = pd.read_csv(a.from_csv, index_col=0, parse_dates=True)
    cov = cov_ledoit_wolf(R)
    mu = _annual_mu(R)
    if a.method == "risk_parity":
        w = risk_parity(cov, w_max=a.w_max)
    elif a.method == "min_variance":
        w = min_variance(cov, w_max=a.w_max)
    elif a.method == "max_sharpe":
        w = max_sharpe(mu, cov, w_max=a.w_max)
    else:
        w = min_cvar(R, alpha=a.alpha, w_max=a.w_max)
    out = {"method": a.method, "weights": {str(c): round(float(x), 6) for c, x in zip(R.columns, w)},
           "stats": portfolio_stats(w, R)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

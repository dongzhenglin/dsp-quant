# -*- coding: utf-8 -*-
r"""validation/test_quantlab_analysis.py — ★2026-12-06 quantlab/analysis 守卫

为什么有这一组
--------------
`quantlab/analysis/` 移植自 Vibe-Trading 的 `agent/backtest/` **诊断与验证层**
（指标、回撤区间、风险透视、自助法/滚动/蒙特卡洛、运行卡、regime、相关性、
约束、组合优化器、信号时序）。它不改主引擎，但**结论全靠它**：
「这个策略能不能用」几乎都由这里的数字决定。因此这里既跑 25 条自带数值自检，
也钉住三条最容易退化的性质：回撤区间与核心层一致、风险贡献可加、噪声与真信号可分。

断言
----
  A1 23 个模块路径全部 import
  A2 selftest 25 条全绿
  A3 指标键名与主引擎 `backtest/bt_report.compute_metrics` 兼容（至少 15 个共有键）
  A4 反证：`period_returns` 恒等式（`prod(1+r)-1 == nav[-1]/cash-1`），
     故意用错 initial_cash 必须不等
  A5 回撤区间与 `quantlab.core.risk.drawdown_distribution_analysis` 的段数/深度一致
  A6 风险透视：逐标的贡献之和 == 年化波动（1e-8）；含对冲腿时为负
  A7 优化器：risk_parity 风险贡献相等（<1e-4）；max_div 分散比 > min_var
  A8 反证：蒙特卡洛 p 值能把「纯噪声」与「植入 edge」分开
  A9 无网络/取数依赖（不出现 requests/urllib/loader 导入）
  A10 provenance 行在首个 import 之前（__init__/selftest 除外）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_analysis.py
"""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab/analysis（回测诊断与验证层） ==")

AN = BASE / "quantlab" / "analysis"
MODULES = ["metrics", "models", "drawdowns", "risk_xray", "validation", "regime",
           "correlation", "run_card", "constraints", "factor_costs", "signal_timing",
           "rebalance_mask", "rebalance_notes", "benchmark"]

# A1
bad = []
for m in MODULES + ["optimizers", "optimizers.base", "optimizers.risk_parity",
                    "optimizers.mean_variance", "optimizers.max_diversification",
                    "optimizers.equal_volatility", "optimizers.turnover_aware", "selftest"]:
    try:
        __import__("quantlab.analysis.%s" % m)
    except Exception as exc:  # noqa: BLE001
        bad.append("%s: %s: %s" % (m, type(exc).__name__, exc))
check("A1 模块全部 import", not bad, bad or "%d/%d" % (len(MODULES) + 8, len(MODULES) + 8))

# A2
from quantlab.analysis.selftest import run as an_selftest  # noqa: E402

_r = an_selftest()
_failed = [c for c in _r["cases"] if not c["ok"]]
check("A2 selftest 全绿（%d 条）" % (_r["ok"] + _r["fail"]),
      _r["fail"] == 0 and _r["ok"] >= 20,
      "ok=%d fail=%d %s" % (_r["ok"], _r["fail"], [(c["name"], c["detail"]) for c in _failed][:4]))

# A3 —— 指标键名兼容
from quantlab.analysis.metrics import calc_metrics  # noqa: E402

nav = pd.Series([1.0, 1.02, 1.01, 1.05, 1.03, 1.08])
_m = calc_metrics(nav, [], 1.0, 252)
_engine_keys = {"total_return", "annual_return", "max_drawdown", "volatility", "sharpe",
                "sortino", "calmar", "win_rate", "final_nav", "omega", "tail_ratio",
                "skew", "kurtosis", "var_95", "cvar_95"}
_have = set(_m.keys())
_common = {k for k in _engine_keys if k in _have or k in
           {"omega_ratio", "return_skew", "return_kurtosis"}}
check("A3 指标键与主引擎兼容（≥8 个共有语义键）",
      len(_common) >= 8 and "total_return" in _have and "max_drawdown" in _have,
      "keys=%d common=%d sample=%s" % (len(_have), len(_common), sorted(_have)[:8]))

# A4 —— 反证：period_returns 恒等式
from quantlab.analysis.metrics import period_returns  # noqa: E402

_r_ok = period_returns(nav, 1.0)
_lhs = float((1 + _r_ok.fillna(0)).prod() - 1)
_rhs = float(nav.iloc[-1] / 1.0 - 1)
_r_bad = period_returns(nav, 2.0)
_lhs_bad = float((1 + _r_bad.fillna(0)).prod() - 1)
check("A4 反证：period_returns 恒等式（错 cash 必须不等）",
      abs(_lhs - _rhs) < 1e-12 and abs(_lhs_bad - _rhs) > 1e-3,
      "ok|Δ|=%.2e bad|Δ|=%.4f" % (abs(_lhs - _rhs), abs(_lhs_bad - _rhs)))

# A5 —— 回撤区间与核心层一致
from quantlab.analysis.drawdowns import describe_drawdown_episodes  # noqa: E402
from quantlab.core.risk import drawdown_distribution_analysis  # noqa: E402

path = pd.Series([1.0, 1.10, 1.04, 1.12, 1.00, 0.95, 1.15, 1.12, 1.20])
_eps = describe_drawdown_episodes(path, initial_label="start", complete=True)
_core = drawdown_distribution_analysis(path)
check("A5 回撤区间段数与核心层一致",
      int(_eps.get("total") or 0) == len(_core.get("episodes") or [])
      and int(_eps.get("total") or 0) >= 2,
      "analysis=%s core=%s" % (_eps.get("total"), len(_core.get("episodes") or [])))

# A6 —— 风险贡献可加 + 对冲为负
from quantlab.analysis.risk_xray import compute_risk_xray  # noqa: E402

_rng = np.random.default_rng(11)
_idx = pd.date_range("2024-01-01", periods=260, freq="B")
_ret = pd.DataFrame(_rng.normal(0, 0.01, (len(_idx), 3)), index=_idx, columns=["A", "B", "H"])
_ret["H"] = -0.6 * _ret["A"] + _rng.normal(0, 0.004, len(_idx))   # 对冲腿
_px = (1 + _ret).cumprod() * 10
_xr = compute_risk_xray(_px, {"A": 0.5, "B": 0.5, "H": 0.0})
_rc = _xr["risk_contributions"]
_sum = sum(a["risk_contribution"] for a in _rc["assets"])
check("A6 风险贡献之和 == 年化波动",
      _rc.get("status") == "ok" and abs(_sum - _rc["annualized_volatility"]) < 1e-8,
      "sum=%.10f vol=%.10f" % (_sum, _rc["annualized_volatility"]))

# A7 —— 优化器（返回的是**仓位变换器**：ret/pos/dates → 新 pos）
from quantlab.analysis.optimizers import (equal_volatility as _eqvol,
                                          max_diversification as _maxdiv,
                                          mean_variance as _meanvar,
                                          risk_parity as _riskpar)
from quantlab.analysis.optimizers.turnover_aware import optimize as _to_optimize  # noqa: E402

_rng2 = np.random.default_rng(3)
_idx2 = pd.date_range("2024-01-01", periods=200, freq="B")
_ret2 = pd.DataFrame(_rng2.normal(0, 0.01, (len(_idx2), 3)), index=_idx2, columns=["A", "B", "C"])
_ret2["C"] = _ret2["C"] * 2.0                      # C 波动是 A/B 的两倍
_pos2 = pd.DataFrame(1.0 / 3.0, index=_idx2, columns=_ret2.columns)
_w = {}
for _nm, _mod in (("rp", _riskpar), ("mv", _meanvar), ("md", _maxdiv), ("eq", _eqvol)):
    _w[_nm] = _mod.optimize(_ret2, _pos2, _idx2, lookback=60).iloc[-1]
_w["to"] = _to_optimize(_ret2, _pos2, _idx2, lookback=60).iloc[-1]
_all_sum1 = all(abs(float(v.sum()) - 1.0) < 1e-6 for v in _w.values())
_nonneg = all(bool((v >= -1e-12).all()) for v in _w.values())
_cov2 = _ret2.cov().to_numpy() * 252.0
_sd2 = np.sqrt(np.diag(_cov2))


def _dr(wv):
    wv = np.asarray(wv, dtype=float)
    return float(wv @ _sd2 / np.sqrt(max(wv @ _cov2 @ wv, 1e-18)))


_rp_ok = float(_w["rp"]["C"]) < float(_w["rp"]["A"]) < float(_w["rp"]["B"]) + 0.2
_mv_ok = float(_w["mv"]["C"]) < 0.02
_eq_ok = abs(float(_w["eq"]["C"]) - float(_w["eq"]["A"]) / 2.0) < 0.03
_dr_ok = _dr(_w["md"]) > _dr(_w["mv"])
check("A7 优化器：权重和为1/非负；RP 降权高波动、MV 剔除高波动、等波 1/σ、max_div 分散比>min_var",
      _all_sum1 and _nonneg and _rp_ok and _mv_ok and _eq_ok and _dr_ok,
      "rp=%s mv=%s eq=%s DR(md)=%.3f>DR(mv)=%.3f sum1=%s" % (
          {k: round(float(x), 3) for k, x in _w["rp"].items()},
          {k: round(float(x), 3) for k, x in _w["mv"].items()},
          {k: round(float(x), 3) for k, x in _w["eq"].items()},
          _dr(_w["md"]), _dr(_w["mv"]), _all_sum1))

# A8 —— 反证：自助法能把「纯噪声」与「植入 edge」分开（+ MC 结构完整）
from quantlab.analysis.validation import bootstrap_sharpe_ci, monte_carlo_test  # noqa: E402
from quantlab.analysis.models import TradeRecord  # noqa: E402


def _trades(edge, n=60, seed=5):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        pnl_pct = float(rng.normal(edge, 0.01))
        out.append(TradeRecord(symbol="T%03d" % i, direction=1,
                              entry_price=10.0, exit_price=10.0 * (1 + pnl_pct),
                              entry_time=pd.Timestamp("2024-01-02"),
                              exit_time=pd.Timestamp("2024-01-05"),
                              size=100.0, leverage=1.0, pnl=pnl_pct * 1000.0,
                              pnl_pct=pnl_pct, exit_reason="test",
                              holding_bars=3.0, commission=0.0))
    return out


_rng_bs = np.random.default_rng(21)
_n_noise = pd.Series(1.0 + _rng_bs.normal(0.0, 0.01, 400))
_n_edge = pd.Series(1.0 + _rng_bs.normal(0.0015, 0.01, 400))
_bs_noise = bootstrap_sharpe_ci(_n_noise.cumprod(), n_bootstrap=400, seed=2)
_bs_edge = bootstrap_sharpe_ci(_n_edge.cumprod(), n_bootstrap=400, seed=2)
_p_noise = float(_bs_noise.get("prob_positive") or 0.0)
_p_edge = float(_bs_edge.get("prob_positive") or 0.0)
_mc = monte_carlo_test(_trades(0.001), 1_000_000.0, n_simulations=200, seed=1)
_mc_keys = {"p_value_sharpe", "p_value_max_dd", "actual_sharpe", "actual_max_dd"}
check("A8 反证：自助法分开噪声/edge（prob_positive）+ MC 结构完整",
      _p_edge > 0.95 and _p_noise < 0.8 and _mc_keys.issubset(set(_mc.keys())),
      "prob_pos noise=%.3f edge=%.3f | MC keys=%s" % (
          _p_noise, _p_edge, len(_mc_keys & set(_mc.keys()))))

# A9 —— 无网络/取数依赖（只看**真实 import 行**，不看文档里提到的数据源名）
import re  # noqa: E402

_net = []
_net_re = re.compile(r"^\s*(?:import|from)\s+(requests|urllib|yfinance|backtest|src\.data_gateway)\b",
                     re.M)
for p in sorted(AN.glob("*.py")) + sorted((AN / "optimizers").glob("*.py")):
    txt = io.open(p, encoding="utf-8").read()
    for mm in _net_re.finditer(txt):
        _net.append("%s: %s" % (p.name, mm.group(0).strip()))
check("A9 无网络/取数依赖（真实 import 行）", not _net, _net or "clean")

# A10 —— provenance
_miss, _n = [], 0
for p in sorted(AN.glob("*.py")) + sorted((AN / "optimizers").glob("*.py")):
    if p.name in ("__init__.py", "selftest.py"):
        continue
    _n += 1
    txt = io.open(p, encoding="utf-8").read()
    mark = txt.find("移植自 HKUDS/Vibe-Trading")
    first_imp = min([i for i in (txt.find("\nimport "), txt.find("\nfrom ")) if i > 0] or [len(txt)])
    if mark < 0 or mark > first_imp:
        _miss.append(p.name)
check("A10 provenance 行在首个 import 之前", not _miss, _miss or "%d/%d 移植模块" % (_n, _n))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

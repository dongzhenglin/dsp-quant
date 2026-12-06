"""Portfolio optimizer package.

Provides five weighting schemes:
- equal_volatility: inverse-volatility weights
- risk_parity: equal risk contribution (Spinu-style)
- mean_variance: max Sharpe via scipy
- max_diversification: maximize diversification ratio
- turnover_aware: mean-variance utility with an L1 turnover penalty

Select via ``optimizer`` in ``config.json``; default is off (1/N).
Add a new optimizer by dropping a module here that exposes ``optimize()``.

移植说明：与上游逐字一致（仅加来源标记）。``scipy`` 在 scipy>=1.18 可用，
因此五个优化器全部可用、无需降级分支。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/optimizers/__init__.py @ 2026-12-06

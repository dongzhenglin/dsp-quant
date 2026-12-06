# -*- coding: utf-8 -*-
r"""validation/factor_chain — 因子链回测（五阶段：数据体检 → 因子计算与存储 → IC/分层 →
全量回测 → 样本外验证与过拟合检测）

统一「因子」（alpha191 / 内部因子池）与「工厂」（AlphaGPT 蒸馏公式候选）到同一面板、
同一口径上评估，并将结果落到 `output/factor_chain/`，供「因子」页与「工厂」页互链消费。

入口：`validation/factor_chain/cli.py`（audit / store / ic / backtest / oos / verify / all）
"""
from validation.factor_chain.common import (  # noqa: F401
    COST_ONE_WAY, GATE_IC_MEAN, GATE_TURNOVER, HORIZONS, OUT_DIR, REPORT_DIR, STORE_DIR,
    anchor_factors, alpha191_factors, factory_candidates, factory_factors, forward_return,
    ic_stats, layered_backtest, load_panel, newey_west_t, panel_bt, rank_ic_series,
    concentration_check, turnover_series,
)

__all__ = ["load_panel", "panel_bt", "alpha191_factors", "factory_factors",
           "factory_candidates", "anchor_factors", "forward_return", "rank_ic_series",
           "ic_stats", "newey_west_t", "layered_backtest", "turnover_series",
           "concentration_check", "OUT_DIR", "STORE_DIR", "REPORT_DIR", "HORIZONS",
           "COST_ONE_WAY", "GATE_IC_MEAN", "GATE_TURNOVER"]

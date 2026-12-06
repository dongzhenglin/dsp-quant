# -*- coding: utf-8 -*-
"""quantlab.analysis — 回测诊断与验证层（移植自 HKUDS/Vibe-Trading 的 ``agent/backtest/``）。

本层只做**指标 / 诊断 / 验证 / 组合权重**，不做撮合、不取数、不写数据库：

指标与模型
    - ``metrics``           年化因子、逐 bar 收益、完整指标集（total_return / max_drawdown /
                            sharpe / sortino / calmar / omega / tail_ratio / profit_factor /
                            avg_turnover…，key 名与上游一致）、逐票与按平仓原因统计、换手序列
    - ``models``            TradeRecord / FillRecord / Position / EquitySnapshot（frozen dataclass）

回撤与风险透视
    - ``drawdowns``         回撤区间分解（峰/谷/恢复日期、深度、bar 计 duration、未恢复区间）
    - ``risk_xray``         组合风险透视：集中度、暴露、波动、Euler 风险贡献、回撤区间、
                            VaR/ES、分散化比率、相关性；附 Markdown 渲染与 JSON 写出

验证
    - ``validation``        Monte Carlo 置换检验、Bootstrap Sharpe 置信区间、Walk-Forward 一致性
    - ``signal_timing``     策略源码静态检查：返回值上未声明的额外 shift（前瞻/双重延迟）

横截面与 regime
    - ``correlation``       相关矩阵（Pearson / Spearman）+ 覆盖度报告（注入价格帧）
    - ``regime``            相关 regime 时间线：边密度 + 滞回状态机（注入价格帧）
    - ``benchmark``         基准的纯帧计算（买入持有、窗口内收益、对齐收益序列）

组合构建
    - ``constraints``       组合约束层（单票上限/下限、分组暴露上限），作用于优化器输出
    - ``optimizers``        等波动率、风险平价、均值方差、最大分散化、换手感知五个优化器
    - ``factor_costs``      ADV 容量上限 + 市场冲击 + 融券成本（冲击模型复用 ``quantlab.core.impact``）
    - ``rebalance_mask``    日历再平衡日的执行契约（偏移别名 / ISO 日期表）
    - ``rebalance_notes``   逐次再平衡的换手与权重漂移明细 + 执行侧成交证据

可复现性
    - ``run_card``          运行卡（schema + writer，输出目录显式传入，默认
                            ``output/quantlab/run_cards/``）

自检
    - ``selftest``          ``run() -> dict``，对合成数据跑一组手算可核对的断言

约定：对外只收内存 DataFrame / dict；数学原语在 ``quantlab.core``（惰性导入，
core 尚未落地时本层仍可 import）；不产生任何买入指令。
移植契约见 ``quantlab/PORTING.md``。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/__init__.py @ 2026-12-06（本文件为 quantlab 新写：子模块清单与 __version__）

from __future__ import annotations

__version__ = "0.1.0"

# 子模块清单（供文档/反射用；**不**在此 import，避免 import 期计算与循环依赖）。
SUBMODULES = (
    "benchmark",
    "constraints",
    "correlation",
    "drawdowns",
    "factor_costs",
    "metrics",
    "models",
    "optimizers",
    "rebalance_mask",
    "rebalance_notes",
    "regime",
    "risk_xray",
    "run_card",
    "selftest",
    "signal_timing",
    "validation",
)

__all__ = ["__version__", "SUBMODULES"]

# -*- coding: utf-8 -*-
"""quantlab — 移植自 HKUDS/Vibe-Trading 的量化研究工具箱。

四块能力：
  core      纯数学原语（风险度量、多重检验、交叉验证、事件研究、因子模型、
            中性化、多因子组合、归因、冲击成本、时序、期权、固收、信用、HRP…）
  analysis  回测诊断与验证（指标、回撤区间、风险透视、自助法/滚动/MC 验证、
            运行卡、regime、相关性、约束、组合优化器、信号时序）
  factors   因子算子库 + alpha 注册表 + 478 alpha zoo + 严格 IC 基准（含随机对照）
  strategy  策略库与衰减监控、反过拟合守卫
  adapters  DSHQuant 数据桥（bars.db / panel / 回测产出 → quantlab 输入）

设计原则：纯函数、无网络、无副作用；不改变 DSHQuant 决策链与回测主引擎。
移植契约见 `quantlab/PORTING.md`。
"""

__version__ = "0.1.0"

PROVENANCE = {
    "upstream": "https://github.com/HKUDS/Vibe-Trading",
    "license": "MIT",
    "snapshot": "2026-12-06",
    "ported": ["agent/src/quantlib", "agent/backtest", "agent/src/factors",
               "agent/src/strategy_store", "agent/src/strategy_discovery"],
}

__all__ = ["__version__", "PROVENANCE"]

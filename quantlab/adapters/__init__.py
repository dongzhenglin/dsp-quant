# -*- coding: utf-8 -*-
"""quantlab.adapters — DSHQuant 数据桥。

| 模块 | 作用 |
|---|---|
| `data` | bars.db / sector.db → 宽表面板（qfq 收盘、PIT 股票池、交易日历、指数基准） |
| `backtest` | 主引擎回测产出（归档/收益序列）→ 深度体检（指标/回撤区间/VaR/自助法/滚动/DSR/regime） |
| `factor_bench` | 真实 A 股面板 → 478 alpha 严格 IC 基准（含随机对照与 OOS 门） |

约定：只读数据库、不写生产表；输出 JSON 安全；缺失数据显式 `available: false`。
"""

__all__ = ["data", "backtest", "factor_bench"]

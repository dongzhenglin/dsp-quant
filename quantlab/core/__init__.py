# -*- coding: utf-8 -*-
"""quantlab.core — 纯数学原语层（移植自 HKUDS/Vibe-Trading 的 ``agent/src/quantlib``）。

本层只做数学：无网络、无数据库、无文件 IO、无 DSHQuant 依赖，输入输出都是
内存里的 ``float`` / ``numpy`` / ``pandas`` 对象。上层（``quantlab.analysis``、
``quantlab.factors``、``quantlab.adapters``）负责取数与编排，本层不取数。

与上游一致，**本文件不 import 任何子模块**：某个域的可选后端缺失，不应该
连带其它域无法 import。按需直接 import 子模块即可::

    from quantlab.core.options import implied_volatility
    from quantlab.core.risk import historical_var
    from quantlab.core.selftest import run

子模块（21 个，全部可用）：
  options          Black-Scholes 定价/Greeks、隐含波动率反解、障碍期权
  fixedincome      债券定价、YTM、久期/凸性/DV01、NS/Svensson 曲线拟合
  credit           Altman Z、Merton/KMV、CDS 与信用利差、信用 VaR
  timeseries       单位根/协整/Granger/异方差/自相关/VIF、OU 拟合、自助法
  risk             VaR/CVaR、回撤、溃疡指数、蒙特卡洛、EVT 尾部拟合
  var_backtest     Kupiec/Christoffersen 覆盖检验、Basel 交通灯
  multipletesting  收缩夏普、CSCV/PBO、BH-FDR 多重检验校正
  crossvalidation  净化（purge）+ 禁运（embargo）交叉验证、边界泄漏审计
  eventstudy       事件窗口异常收益（CAR/CAAR、Patell、BMP、Corrado）
  factormodel      截面风格暴露、因子收益、风格漂移、因子 IC
  neutralization   逐期 OLS/WLS 中性化残差、截面 PCA 因子
  combination      IC/ICIR 加权、walk-forward 多因子合成
  attribution      Brinson-Fachler 归因 + Carino 多期链接
  impact           市场冲击与滑点模型（平方根/线性/固定/延迟执行）
  copula           Clayton/Gumbel/Frank/高斯 copula 与尾部相依
  volatility       Heston 定价、已实现隐含波动率曲面构建与体检
  portfolio        相关性距离、准对角化、逆方差、层次风险平价（HRP）
  microstructure   Roll 有效价差、Amihud 非流动性、Kyle's λ、VPIN
  units            显式利率单位比较（decimal / percent / bp）
  selftest         合成数据自检：``run() -> dict``，33 个数值用例
  （以上 19 个移植模块 + selftest + 本文件）

未移植的子模块（上游存在，原因各一行）：
  fundmath     未移植原因：依赖 ``src.entities.cashflow`` / ``src.entities.models``
               （CashFlowSeries、normalize_date），该实体层不在本次移植范围。
  performance  未移植原因：同上，客户端资金加权收益（XIRR/TWR）依赖
               ``src.entities.cashflow`` 与 ``src.entities.models``。
  valuation/   未移植原因：整个子包（dcf/comps/contracts/threestatement）依赖
               ``src.entities.models.normalize_currency``。
  artifact     未移植原因：``valuation/artifact.py`` 依赖 ``src.entities.models``
               与 openpyxl/python-pptx，输出的是估值底稿而非数学原语。

依赖约定：
  * 生产 venv 只有 numpy / pandas / scipy / scikit-learn，**没有** statsmodels、
    arch、cvxpy、bottleneck。
  * 能用 numpy/scipy 等价实现的，已在本层直接实现（例如 ``timeseries.adf_test``
    用 OLS + MacKinnon 响应面，``heteroscedasticity_test`` 用辅助回归 LM 统计量）。
  * 无法等价实现的（``timeseries.fit_garch`` 需 arch、``fit_markov_regime`` 需
    statsmodels），保留上游签名，**只在调用时**抛
    ``RuntimeError("需要 <包>：pip install <包>")``，绝不在 import 期失败，
    也绝不返回假数字。

移植契约见 ``quantlab/PORTING.md``。
"""

__version__ = "0.1.0"

#: 可用子模块名（按依赖顺序无关，全部无第三方可选依赖）。
SUBMODULES = (
    "attribution",
    "combination",
    "copula",
    "credit",
    "crossvalidation",
    "eventstudy",
    "factormodel",
    "fixedincome",
    "impact",
    "microstructure",
    "multipletesting",
    "neutralization",
    "options",
    "portfolio",
    "risk",
    "timeseries",
    "units",
    "var_backtest",
    "volatility",
)

#: 上游有、本层未移植的模块 → 未移植原因（与模块 docstring 同源）。
NOT_PORTED = {
    "fundmath": "依赖 src.entities.cashflow / src.entities.models（实体层不在移植范围）",
    "performance": "依赖 src.entities.cashflow / src.entities.models（同上）",
    "valuation/": "子包依赖 src.entities.models.normalize_currency",
    "valuation/artifact": "依赖 src.entities.models 与 openpyxl/python-pptx",
}

__all__ = ["__version__", "SUBMODULES", "NOT_PORTED"]

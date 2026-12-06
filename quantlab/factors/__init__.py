# -*- coding: utf-8 -*-
"""quantlab.factors — 算子层 + 478 alpha zoo + 严格 IC 基准。

上游包 ``agent/src/factors/`` 的完整移植。四块能力:

===============  ==============================================================
``base``         算子层。``rank / zscore / zscore_by_group / scale / ts_rank /
                 ts_corr / ts_cov / ts_mean / ts_std / ts_slope / ts_resi /
                 ts_max / ts_min / ts_argmax / ts_argmin / delta / decay_linear /
                 signed_power / observed_over / safe_div / vwap /
                 geometric_wma / downside_beta / factor_residuals``
                 + ``Market`` 枚举 + ``Alpha`` / ``AlphaCompute``。
                 **面板契约写在 ``base.py`` 模块 docstring 里,先读那里。**
``registry``     ``AlphaMeta``(pydantic v2,``extra="forbid", frozen=True``)、
                 ``Registry``(AST 扫 zoo、惰性 import、NaN/inf/形状校验)、
                 ``load_alpha_meta_from_py``、``get_default_registry``。
``zoo/``         5 个库,真实注册数 **478**:
                 alpha101=101、gtja191=191、qlib158=154、academic=12、
                 fundamental=20(见 ``selftest.run()`` 的实测值)。
``analysis``     ``compute_ic_series``(逐日 Spearman IC)、
                 ``compute_group_equity``(分层回测净值)。
``bench``        严格基准:行内洗牌随机对照、配对 alpha、t 统计、
                 ``StrictThresholds``、``categorise_strict``、``run_bench_strict``。
``data_availability``  字段级可得性契约(``build_availability_contract`` 等),纯函数。
``research_contract``  研究运行溯源契约(``build_bench_research_contract``),
                 被 ``bench`` 使用,故一并移植。
``universes``    基准 universe 表 + 四个纯函数(``split_supported_alphas`` /
                 ``validate_data_requirements`` / ``enrich_panel`` /
                 ``fundamental_exclusion_error``),被 ``bench`` 使用。
                 **一个数据加载器都不带**(``load=None``、``attach=None``)。
``selftest``     自检入口 ``run() -> {"ok", "fail", "cases"}``。
``warmup_contracts.json`` 上游原样拷贝的预热期契约表。

面板契约(摘要,完整版见 ``base.py``)
------------------------------------
``panel`` 是 ``dict[str, pd.DataFrame]``,**每个 value 都是宽表**:
``index = 交易日 DatetimeIndex``(升序)、``columns = 证券代码``(str),
所有 key 形状一致。zoo 读取的 key(按使用频次):``close`` 395、``volume`` 155、
``high`` 101、``low`` 95、``open`` 59、``vwap`` 43、``amount`` 4,另有
``sector``(19 个 ``requires_sector=True`` 的 alpha)与 ``fund:*`` / ``val:*``
(20 个基本面 alpha)。最小可用面板 = ``open/high/low/close/volume/amount/vwap``。

``compute(panel) -> pd.DataFrame`` 返回与 ``panel["close"]`` **同形状**的宽表,
预热期 NaN,禁止 ±inf,禁止 >95% NaN(``Registry._validate_output`` 强制)。
alpha 的 ``columns_required`` 有任一 key 不在 panel 里 →
``Registry.compute`` 抛 ``SkipAlpha``(这是**契约行为,不是崩溃**):缺列时
"不可用"必须显式报告,而不是拿 NaN 冒充。

前向收益怎么进基准:``bench.run_bench_strict`` **只吃内存面板,不取数**。
默认从 ``panel["close"]`` 现算 —— ``horizon=1``:
``close.pct_change(fill_method=None).shift(-1)``(下一根 bar 收益,对齐到因子行);
``horizon=h>1``: ``close[t+h]/close[t]-1``,并按末端锚定抽稀成非重叠样本。
也可以把外部已对齐的前向收益矩阵用 ``forward_returns=`` 直接传进去
(DSHQuant 里由 ``quantlab.adapters`` 从 bars.db 生成)。

未移植的上游模块(为什么)
--------------------------
* ``cli_handlers.py`` — 上游 CLI/JSON 入口,依赖 ``src.tools.*`` 工具层与
  config 层;DSHQuant 的入口是 ``quantlab.adapters`` 与既有 CLI,不需要。
* ``compare_runner.py`` — alpha 两两比较工具(依赖 universe 加载器/网络)。
* ``audit.py`` — 走文件系统落盘的研究审计,依赖上游 config 与路径约定。
* ``research_contract.py`` — **已移植**:``bench.py`` 需要
  ``build_bench_research_contract``,它是纯函数(无 IO、无网络)。
* ``universes/registry.py`` + ``universes/spec.py`` — **已移植**为单文件
  ``universes.py``:保留表与四个纯函数,去掉全部抓数函数
  (``csi300`` / ``sp500`` / ``nifty100`` 的 ``load_panel``、``_panel.py`` 的
  retry、``sources.py`` 的 SEC / 估值抓取、``backtest.loaders.cn_adjust`` 复权
  与 ``src.config.accessor`` 的 token)。取数归 ``quantlab.adapters``。
* ``bench_runner.py``(非 strict 版)— 被 ``bench_runner_strict.py`` 取代,
  strict 版不需要它(上游 docstring 亦作此说明),故不移植。
* ``src/tools/alpha_bench_tool.py`` — 工具层 + 网络面板加载器。
  ``run_bench_strict`` 原本从这里取 ``_MAX_HORIZON`` / ``_parse_period`` /
  ``_compute_forward_returns`` / ``_load_universe_panel``:前两个纯函数搬进
  ``bench.py``(``_MAX_HORIZON`` / ``compute_forward_returns``),
  ``_load_universe_panel`` 换成"由调用方传入面板",``_parse_period`` 不移植
  (period 只作标签透传)。

约束
----
无网络、无数据库、import 期不落盘。pandas 3.0 兼容:所有 ``pct_change``
都显式 ``fill_method=None``,不用 ``Series.append`` / ``iteritems`` /
``inplace=True``。bottleneck 未安装,``_backend`` 走纯 pandas/numpy 回退
(``HAS_BOTTLENECK`` 恒 False),不会 import 失败。
"""
# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/factors/__init__.py @ 2026-12-06

from __future__ import annotations

from quantlab.factors.base import (
    Alpha,
    AlphaCompute,
    Market,
    decay_linear,
    delta,
    factor_residuals,
    geometric_wma,
    downside_beta,
    observed_over,
    rank,
    safe_div,
    scale,
    signed_power,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_max,
    ts_mean,
    ts_min,
    ts_rank,
    ts_resi,
    ts_slope,
    ts_std,
    vwap,
    zscore,
    zscore_by_group,
)

__version__ = "0.1.0"

#: 本包移植来源(与 ``quantlab/PORTING.md`` 一致)。
PROVENANCE = {
    "upstream": "https://github.com/HKUDS/Vibe-Trading",
    "license": "MIT",
    "snapshot": "2026-12-06",
    "source_path": "agent/src/factors",
}

#: 子模块清单(导入即用,不含 zoo 内部模块)。
SUBMODULES = (
    "base",
    "registry",
    "analysis",
    "bench",
    "data_availability",
    "research_contract",
    "universes",
    "selftest",
    "zoo",
)

__all__ = [
    "Alpha",
    "AlphaCompute",
    "Market",
    "PROVENANCE",
    "SUBMODULES",
    "__version__",
    "decay_linear",
    "delta",
    "downside_beta",
    "factor_residuals",
    "geometric_wma",
    "observed_over",
    "rank",
    "safe_div",
    "scale",
    "signed_power",
    "ts_argmax",
    "ts_argmin",
    "ts_corr",
    "ts_cov",
    "ts_max",
    "ts_mean",
    "ts_min",
    "ts_rank",
    "ts_resi",
    "ts_slope",
    "ts_std",
    "vwap",
    "zscore",
    "zscore_by_group",
]

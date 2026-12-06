# -*- coding: utf-8 -*-
"""基准 universe 注册表(纯声明式移植版:不含任何数据加载器 / 网络 / token)。

上游这里是一张"每个界面都读"的表:工具层、REST、CLI、bench runner 都从
:data:`BENCH_UNIVERSES` 派生 universe 列表、别名、readiness 与报错文案。
DSHQuant 移植保留 **表 + 四个纯函数**(``split_supported_alphas`` /
``validate_data_requirements`` / ``enrich_panel`` /
``fundamental_exclusion_error``),原因是 ``bench.run_bench_strict`` 用它们
做两件事:

1. 一个声明了 ``fund:*`` 列的 alpha,在"装不出 ``fund:*``"的 universe 上
   被**显式排除并披露**(``universe_excluded``),而不是让整场 bench 挂掉;
2. ``enrich_panel`` 是 "把 panel 缺的声明列补齐" 的挂载点。

**与上游的强制差异(去依赖,不改语义):**

* 上游 ``BENCH_UNIVERSES`` 的每个 entry 都带 ``load=load_panel``(Tushare /
  SEC / NSE 抓数,``backtest.loaders.cn_adjust`` 复权,``src.config.accessor``
  读 token)和 ``attach=...`` 抓数函数。本移植**一个数据函数都不带**:
  ``load`` 恒为 ``None``,``ColumnSource.attach`` 恒为 ``None``,
  ``sector_attach`` 恒为 ``None``。取数归 ``quantlab.adapters``(bars.db /
  panel 构建),bench 只吃**已经建好的内存 panel**。
* 因为 ``load`` 恒为 None,上游用 ``load is None`` 判定"单资产 universe"
  的写法会失效,所以 :class:`BenchUniverse` 把 ``single_asset`` 提升为
  **显式字段**(默认 False)。语义不变:``btc-usdt`` 仍被显式列出、仍被拒绝
  bench,理由仍是"单资产没有截面"。
* ``enrich_panel`` 因此退化为"只补它真能补的":没有 attach 的列族原样缺着,
  由 ``Registry.compute`` 的 ``SkipAlpha`` 显式报告不可用。这比让 bench 自己
  联网抓数更符合本包"纯函数、无 IO"的契约。

依赖方向:本模块只 import ``dataclasses`` / ``typing``,不 import
``registry`` / ``bench``,因此可以被两者安全引用而不成环。
"""
# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/factors/universes/registry.py +
# agent/src/factors/universes/spec.py @ 2026-12-06

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

__all__ = [
    "BENCH_UNIVERSES",
    "DEFAULT_BENCH_UNIVERSE",
    "FUNDAMENTAL_PREFIX",
    "BenchUniverse",
    "ColumnSource",
    "enrich_panel",
    "fundamental_exclusion_error",
    "fundamental_keys",
    "fundamental_source_note",
    "get_panel_universe",
    "metadata_aliases",
    "panel_universe_keys",
    "readiness_map",
    "single_asset_keys",
    "split_supported_alphas",
    "validate_data_requirements",
]

PanelLoader = Callable[[str, str], dict[str, Any]]
"""``load(start, end)`` -> 宽表 panel dict。本移植**不提供任何实现**。"""

ColumnAttach = Callable[[dict, dict, list[str], str, str], dict]
"""``attach(enriched, panel, columns, start, end)`` -> enriched panel。"""

SectorAttach = Callable[[dict, dict, str, str], dict]
"""``attach(enriched, panel, start, end)`` -> enriched panel。"""


@dataclass(frozen=True)
class ColumnSource:
    """一个能提供某前缀面板列的来源。

    Attributes:
        prefix: 提供的前缀,如 ``"fund:"`` / ``"val:"``。
        provider: 人类可读的来源名,用于排除提示文案。
        attach: 把请求的列补到 panel 副本上;本移植恒为 ``None``
            (取数在 ``quantlab.adapters``)。
    """

    prefix: str
    provider: str
    attach: ColumnAttach | None = None


@dataclass(frozen=True)
class BenchUniverse:
    """一个基准 universe:身份、readiness、数据声明与补列钩子。

    Attributes:
        key: 工具 / REST / CLI 接受的键。
        label: 展示名。
        metadata_tag: 该 panel 对应的因子元数据 universe(``universe`` 字段)。
        readiness: 只读配置检查,返回 readiness 行(``ready``/``reason``),
            绝不加载数据。
        load: panel 加载器;本移植恒为 ``None``。
        column_sources: 该 universe 能补的列族。
        sector_attach: 选中的 alpha 需要 ``sector`` 而 panel 没带时的钩子。
        single_asset: 是否单资产(无截面可 bench)。上游由 ``load is None``
            派生;本移植不装加载器,故显式声明。
    """

    key: str
    label: str
    metadata_tag: str
    readiness: Callable[[], dict[str, Any]]
    load: PanelLoader | None = None
    column_sources: tuple[ColumnSource, ...] = field(default_factory=tuple)
    sector_attach: SectorAttach | None = None
    single_asset: bool = False

    def serves(self, prefix: str) -> bool:
        """Return whether this universe declares a source for ``prefix``."""
        return any(source.prefix == prefix for source in self.column_sources)


BTC_USDT = BenchUniverse(
    key="btc-usdt",
    label="BTC-USDT",
    metadata_tag="crypto",
    readiness=lambda: {"ready": False, "reason": "single_asset"},
    single_asset=True,
)

#: 展示顺序下的全部基准 universe。普通 dict,便于测试 ``monkeypatch.setitem``。
BENCH_UNIVERSES: dict[str, BenchUniverse] = {
    universe.key: universe
    for universe in (
        BenchUniverse(
            key="csi300",
            label="CSI 300",
            metadata_tag="equity_cn",
            readiness=lambda: {"ready": False, "reason": "adapter_supplied"},
            # A 股基准池由 `quantlab.adapters` 供列：估值(日频) + 财务(PIT 宽表) + 行业。
            # ★2026-12-06：原先只声明 `val:`，导致 14 个 `fund:*` alpha 被
            # `split_supported_alphas` 当成「该 universe 装不出来」而**静默排除**
            # （实测 fundamental zoo 20 个只测了 6 个）。财务宽表接通后补上 `fund:` 源。
            column_sources=(
                ColumnSource("val:", "DSHQuant 估值表 (adapters.fundamental)"),
                ColumnSource("fund:", "DSHQuant 财务宽表 (adapters.fundamental)"),
            ),
        ),
        BenchUniverse(
            key="sp500",
            label="S&P 500",
            metadata_tag="equity_us",
            readiness=lambda: {"ready": False, "reason": "adapter_supplied"},
            # 上游 sp500 用 SEC_FUNDAMENTALS 抓 fund:*。
            column_sources=(ColumnSource("fund:", "SEC US filings (adapters)"),),
        ),
        BenchUniverse(
            key="nifty100",
            label="NIFTY 100",
            metadata_tag="equity_in",
            readiness=lambda: {"ready": False, "reason": "adapter_supplied"},
        ),
        BTC_USDT,
    )
}

DEFAULT_BENCH_UNIVERSE = "csi300"

#: 声明了该前缀列的 alpha,在装不出该前缀列的 universe 上被排除并披露。
#: 其他前缀(``val:``)保留,靠 compute 期的 SkipAlpha 报告缺列。
FUNDAMENTAL_PREFIX = "fund:"


def panel_universe_keys() -> list[str]:
    """返回有截面的 universe 键(展示顺序)。

    Returns:
        面板加载器 / bench 接受的键。
    """
    return [key for key, universe in BENCH_UNIVERSES.items() if not universe.single_asset]


def single_asset_keys() -> list[str]:
    """返回只为"显式拒绝"而列出的单资产 universe 键。

    Returns:
        单资产 universe 键(展示顺序)。
    """
    return [key for key, universe in BENCH_UNIVERSES.items() if universe.single_asset]


def metadata_aliases() -> dict[str, str]:
    """返回 ``{基准键: 因子元数据 universe}`` 映射。

    Returns:
        ``alpha list --universe`` 与 ``/alpha/list`` 使用的别名表。
    """
    return {key: universe.metadata_tag for key, universe in BENCH_UNIVERSES.items()}


def readiness_map() -> dict[str, dict[str, Any]]:
    """返回每个 universe 的纯配置 readiness 行(不加载数据)。

    Returns:
        ``{key: {"ready", "reason", ..., "metadata_tag"}}``,展示顺序。
    """
    return {
        key: {**universe.readiness(), "metadata_tag": universe.metadata_tag}
        for key, universe in BENCH_UNIVERSES.items()
    }


def get_panel_universe(key: str) -> BenchUniverse:
    """把键解析成可 bench 的 universe。

    Args:
        key: 请求的 universe 键。

    Returns:
        注册表条目。

    Raises:
        ValueError: 键指向单资产 universe 或不存在。
    """
    universe = BENCH_UNIVERSES.get(key)
    if universe is not None and universe.single_asset:
        raise ValueError(
            f"{key} is single-asset; cross-sectional IC needs >=2 instruments. "
            f"Supported bench universes: {', '.join(panel_universe_keys())}."
        )
    if universe is None:
        raise ValueError(
            f"universe {key!r} not recognized; expected one of {sorted(panel_universe_keys())}"
        )
    return universe


def _serves(key: str, prefix: str) -> bool:
    universe = BENCH_UNIVERSES.get(key)
    return universe is not None and universe.serves(prefix)


def fundamental_keys() -> list[str]:
    """返回声明了 ``fund:*`` 列的 universe 键。

    Returns:
        键,展示顺序。
    """
    return [
        key
        for key, universe in BENCH_UNIVERSES.items()
        if universe.serves(FUNDAMENTAL_PREFIX)
    ]


def _fundamental_provider_and_labels() -> tuple[str, str]:
    universes = [BENCH_UNIVERSES[key] for key in fundamental_keys()]
    providers = dict.fromkeys(
        source.provider
        for universe in universes
        for source in universe.column_sources
        if source.prefix == FUNDAMENTAL_PREFIX
    )
    return " / ".join(providers), " or ".join(universe.label for universe in universes)


def fundamental_source_note() -> str:
    """返回 ``"<provider> (<keys>)"`` 形式的来源说明。

    Returns:
        用于排除原因与日志的文案。
    """
    return f"{_fundamental_provider_and_labels()[0]} ({', '.join(fundamental_keys())})"


def fundamental_exclusion_error(n_excluded: int, key: str) -> str:
    """返回"选中的 alpha 全被排除"时的错误文案。

    Args:
        n_excluded: 被排除的 alpha 数量。
        key: 请求的 universe 键。

    Returns:
        错误文案。
    """
    provider, labels = _fundamental_provider_and_labels()
    return (
        f"all {n_excluded} selected alphas require {provider} (fund:* inputs); "
        f"the {key!r} universe cannot serve them. Choose the {labels} universe."
    )


def _declared_columns(registry: Any, alpha_id: str) -> list:
    return (registry.get(alpha_id).meta or {}).get("columns_required", [])


def split_supported_alphas(
    registry: Any, alpha_ids: list[str], key: str
) -> tuple[list[str], list[str]]:
    """把选择切成 (可 bench, 被排除) 两部分。

    声明了 ``fund:*`` 列的 alpha 在没有 ``fund:`` 来源的 universe 上被排除并
    披露,而不是让整场 bench 失败;``val:*`` 的 alpha 保留,由 compute 期的
    ``SkipAlpha`` 干净地报缺列。:func:`validate_data_requirements` 是绕过本
    函数调用方的兜底。

    Args:
        registry: 持有被选因子的注册表。
        alpha_ids: 本次 bench 选中的因子。
        key: 请求的 universe 键;未知键不服务任何前缀。

    Returns:
        ``(kept, excluded)``。
    """
    if _serves(key, FUNDAMENTAL_PREFIX):
        return list(alpha_ids), []
    kept: list[str] = []
    excluded: list[str] = []
    for aid in alpha_ids:
        if any(
            str(column).startswith(FUNDAMENTAL_PREFIX)
            for column in _declared_columns(registry, aid)
        ):
            excluded.append(aid)
        else:
            kept.append(aid)
    return kept, excluded


def validate_data_requirements(registry: Any, alpha_ids: list[str], key: str) -> list[str]:
    """在任何取数动作之前校验已知 universe 约束。

    Args:
        registry: 持有被选因子的注册表。
        alpha_ids: 要评估的因子。
        key: 请求的 universe 键。

    Returns:
        需要的 ``fund:*`` 列名。

    Raises:
        ValueError: 向没有 ``fund:`` 来源的 universe 请求了 ``fund:*`` 输入。
    """
    columns = sorted(
        {
            column
            for aid in alpha_ids
            for column in _declared_columns(registry, aid)
            if column.startswith(FUNDAMENTAL_PREFIX)
        }
    )
    if columns and not _serves(key, FUNDAMENTAL_PREFIX):
        provider, labels = _fundamental_provider_and_labels()
        raise ValueError(
            f"Fundamental factor evaluation currently uses {provider}. "
            f"Choose the {labels} universe."
        )
    return columns


def enrich_panel(
    registry: Any, alpha_ids: list[str], panel: dict, key: str, start: str, end: str
) -> dict:
    """把 panel 缺的声明列补上(本移植没有 attach,故只会原样返回)。

    上游在这里调用 universe 的抓数函数补 ``fund:*`` / ``val:*`` / ``sector``。
    DSHQuant 的 panel 由 ``quantlab.adapters`` 建好,本函数保留签名与语义
    (不就地修改、不发明数值),但 ``ColumnSource.attach`` 恒为 ``None``、 
    ``sector_attach`` 恒为 ``None``,所以:已带的列原样保留,缺的列继续缺,
    由 ``Registry.compute`` 的 ``SkipAlpha`` 显式报告。

    Args:
        registry: 注册表。
        alpha_ids: 选中的因子。
        panel: 观测到的价格面板;绝不就地修改、绝不填造数值。
        key: universe 键。
        start: 区间起(``YYYY-MM-DD``);本移植未使用。
        end: 区间止(``YYYY-MM-DD``);本移植未使用。

    Returns:
        ``panel`` 本身(本移植恒如此)。
    """
    validate_data_requirements(registry, alpha_ids, key)
    universe = BENCH_UNIVERSES.get(key)
    if universe is None:
        return panel
    plan = []
    for source in universe.column_sources:
        if source.attach is None:
            continue
        columns = sorted(
            {
                column
                for aid in alpha_ids
                for column in _declared_columns(registry, aid)
                if column.startswith(source.prefix) and column not in panel
            }
        )
        if columns:
            plan.append((source, columns))
    needs_sector = (
        universe.sector_attach is not None
        and "sector" not in panel
        and any(
            (registry.get(aid).meta or {}).get("requires_sector") for aid in alpha_ids
        )
    )
    if not plan and not needs_sector:
        return panel

    enriched = dict(panel)
    for source, columns in plan:
        enriched = source.attach(enriched, panel, columns, start, end)
    if needs_sector:
        enriched = universe.sector_attach(enriched, panel, start, end)
    return enriched

"""逐 regime 策略证据的模型、阈值与 SQLite 持久化（上游 models.py + evidence_store.py 合并）。

合并理由：上游 ``strategy_discovery/models.py``（纯数据 + 阈值）与
``evidence_store.py``（SQLite 落盘）是同一份契约的两半，移植后不再被 tool 层
拆分消费，合并成一个模块可避免两个文件互相 import 造成循环，也让「证据行」
与「存证据的库」在一个 import 里就绪。

三块内容：

1. **数据模型** —— :class:`EvidenceRow`（单条 (strategy, regime) 证据）、
   :class:`StrategySummary`（目录条目）。冻结 dataclass，无 IO。
2. **阈值与纯函数** —— regime 词表、证据阶段阶梯、质量阶梯（adequate /
   marginal / insufficient）、衰减词表（fresh / aging / stale）、覆盖天数、
   盈亏平衡费率、警告串。所有阈值在这里是**唯一事实源**。
3. **持久化** —— :class:`EvidenceStore`，按 ``(strategy_id, regime)`` 主键的
   key/value 风格小库；每次操作一条短连接，非有限浮点在写库前被拒绝。

另有本移植新增的 :func:`evidence_verdict` / :class:`EvidenceVerdict`：上游的
「证据闸门」编排在未移植的 ``facade.py`` 里，这里把它降为**纯函数**，以便
「空证据集绝不能给出正面结论」这条纪律可被单独断言。

存储位置（**非生产**）：默认 ``<quantlab_home>/strategy_evidence.db``，即
``<repo>/runtime/quantlab/strategy_evidence.db``。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_discovery/models.py
#                                     + agent/src/strategy_discovery/evidence_store.py @ 2026-12-06
# 本地适配：默认库路径改由 _shared.evidence_db_path() 解析（替代
# src.config.accessor.get_env_config / src.config.paths.get_runtime_root，
# 上游的 vibe_trading_strategy_discovery_db_path 环境覆盖改为 %QUANTLAB_HOME%）；
# 新增 evidence_verdict / EvidenceVerdict（替代未移植 facade 的证据闸门）。

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from quantlab.strategy._shared import evidence_db_path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Regime 词表
# ---------------------------------------------------------------------------

#: 规范化的市场 regime 标签。证据行必须恰好是其中之一；
#: ``EvidenceRow.__post_init__`` 拒绝其他值。
REGIMES = ("bear_market", "bull_market", "structural")

#: 证据阶段阶梯（上游 issue #969）。每行都要说明产出它的流水线阶段；目前只写
#: ``backtest``（harness 在回测产物上计算），其余阶段预留，便于 holdout /
#: shadow / live 证据后续接入而不改 schema。
EVIDENCE_STAGES = (
    "hypothesis",
    "backtest",
    "holdout",
    "shadow",
    "live_canary",
    "retired",
)

#: 声明「已算出结果」的阶段。处于这些阶段的行必须有 provenance 指名是谁复现的：
#: ``__post_init__`` 拒绝 provenance 为空的行。``hypothesis``（尚无计算）与
#: ``retired``（已撤回）豁免 —— 两者都不声明当前结果。
STAGES_REQUIRING_PROVENANCE = frozenset(
    {"backtest", "holdout", "shadow", "live_canary"}
)

# ---------------------------------------------------------------------------
# 证据质量阶梯
# ---------------------------------------------------------------------------

QUALITY_ADEQUATE = "adequate"
QUALITY_MARGINAL = "marginal"
QUALITY_INSUFFICIENT = "insufficient"

#: 用于比较质量下限、以及把结果按最优在前排序。
QUALITY_ORDER = {
    QUALITY_ADEQUATE: 2,
    QUALITY_MARGINAL: 1,
    QUALITY_INSUFFICIENT: 0,
}

# ---------------------------------------------------------------------------
# 阈值（唯一事实源）
# ---------------------------------------------------------------------------

#: regime 内最少成交笔数，达到后才可能高于 "insufficient"。
MIN_TRADES = 10

#: 证据窗口的最小自然日跨度。低于它时即便成交再多，证据也被压在 "marginal"。
MIN_COVERAGE_DAYS = 730

#: 盈亏平衡费率（bps）低于该值时，策略被视为过度成本敏感，未经显式成本可行性
#: 检查不得推荐。
COST_SENSITIVE_BREAKEVEN_BPS = 5.0

#: 通过硬阈值但落在这些缓冲带内的行标记为 "borderline"，让调用方引用原始数字
#: 而不是结论。
BORDERLINE_TRADE_BUFFER = 5
BORDERLINE_BREAKEVEN_BPS = 10.0
BORDERLINE_COVERAGE_BUFFER_DAYS = 365

# ---------------------------------------------------------------------------
# 证据衰减词表与阈值
# ---------------------------------------------------------------------------

#: 衰减判定词表。在**读取时**由证据自身（窗口新鲜度）算出 —— 从不持久化，
#: 也从不来自模型记忆。
DECAY_FRESH = "fresh"
DECAY_AGING = "aging"
DECAY_STALE = "stale"

#: 证据窗口年龄（距最新 ``date_ranges`` 窗口结束的天数）达到该值即标 ``aging``。
#: 依据是文档化的季度重回测节奏：窗口结束超过约 90 天意味着策略至少错过一个
#: 计划重验周期，因此该行会被加上 ``aged-evidence:`` 警告 —— 但**不**排除，
#: 因为错过一个周期是可恢复的。
DECAY_AGING_EVIDENCE_AGE_DAYS = 90

#: 证据窗口年龄达到该值即 ``stale``，默认推荐中被排除。超过约 180 天意味着至少
#: 连续错过两个季度重回测周期；证据已无法为当前市场背书，因此默认拒用
#: （``include_stale`` 可查看）。边界语义：
#: ``age >= DECAY_STALE_EVIDENCE_AGE_DAYS`` ⇒ stale，
#: 否则 ``age >= DECAY_AGING_EVIDENCE_AGE_DAYS`` ⇒ aging，否则 fresh ——
#: 恰好等于阈值时归入**更严格**的一侧（fail-closed）。
DECAY_STALE_EVIDENCE_AGE_DAYS = 180

# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceRow:
    """单条 (strategy, regime) 证据记录。

    所有 return 类字段都是**小数**（``0.083`` 即 +8.3%），调用方无需猜单位。
    底层产物没记录的可选字段一律 ``None`` —— 绝不填占位数字。
    """

    strategy_id: str
    regime: str
    trades_in_regime: int
    #: 平均在仓资金占比，取值 (0, 1]；未知时为 ``None``。
    position_size: float | None = None
    return_in_regime: float | None = None
    benchmark_in_regime: float | None = None
    excess_in_regime: float | None = None
    sharpe_in_regime: float | None = None
    max_drawdown_in_regime: float | None = None
    #: 每项形如 "YYYY-MM to YYYY-MM"。用 tuple 以保持可哈希 / 冻结友好。
    date_ranges: tuple[str, ...] = ()
    breakeven_fee_bps: float | None = None
    cost_sensitive: bool = False
    evidence_quality: str = QUALITY_INSUFFICIENT
    warnings: tuple[str, ...] = ()
    #: 最近一次 harness 验证的 ISO 日期（"YYYY-MM-DD"），即 as-of 日期。
    last_verified: str = ""
    #: 产出该行的流水线阶段；取值属于 ``EVIDENCE_STAGES``。默认是最弱的声明：
    #: 什么都不说的行不得读作「背后有回测」。
    evidence_stage: str = "hypothesis"
    #: 可复现的产物引用：该行所据以计算的回测运行目录（即来源）。
    provenance: str = ""
    #: JSON 字符串，记录计算该行时用的 regime 标注参数（窗口、牛熊阈值、
    #: Sharpe 年化）。
    regime_definition: str = ""

    def __post_init__(self) -> None:
        if self.regime not in REGIMES:
            raise ValueError(f"invalid regime {self.regime!r}; expected one of {REGIMES}")
        if self.evidence_stage not in EVIDENCE_STAGES:
            raise ValueError(
                f"invalid evidence_stage {self.evidence_stage!r}; "
                f"expected one of {EVIDENCE_STAGES}"
            )
        if self.evidence_stage in STAGES_REQUIRING_PROVENANCE and not self.provenance:
            raise ValueError(
                f"evidence_stage {self.evidence_stage!r} claims a computed "
                f"result, so provenance must name the run it was computed "
                f"from; got an empty provenance for strategy "
                f"{self.strategy_id!r} / regime {self.regime!r}"
            )


@dataclass(frozen=True)
class StrategySummary:
    """目录条目（上游未移植 facade 的 ``list_strategies`` 返回值）。

    ``source`` 为 ``"alpha_zoo"`` 或 ``"sdm"``。``status`` 对应 SDM 生命周期状态，
    alpha zoo 条目没有生命周期，故为 ``None``。
    """

    strategy_id: str
    name: str
    source: str
    description: str | None = None
    status: str | None = None
    universe: str | None = None
    has_evidence: bool = False
    regimes_with_evidence: tuple[str, ...] = field(default=())


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def _parse_month_first(token: str) -> date | None:
    """把 ``YYYY-MM`` 解析为该月第一天。"""
    token = token.strip()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})", token)
    if match is None:
        return None
    year = int(match.group(1))
    month = int(match.group(2))
    if not 1 <= month <= 12:
        return None
    return date(year, month, 1)


def _month_last_day_anchor(start_of_month: date) -> date:
    """返回 ``start_of_month`` 所在月的最后一个自然日。"""
    if start_of_month.month == 12:
        return date(start_of_month.year, 12, 31)
    return date(start_of_month.year, start_of_month.month + 1, 1) - timedelta(days=1)


def coverage_days_from_ranges(date_ranges) -> int:
    """最早区间起点到最晚区间终点的天数跨度。

    每项按 ``"YYYY-MM to YYYY-MM"`` 解析；跨度从最早起始月第一天到最晚结束月
    最后一天。畸形项不贡献任何东西。全部解析失败时返回 ``0``（诚实的零，
    而非编造的跨度）。
    """
    min_start: date | None = None
    max_end: date | None = None

    for entry in date_ranges:
        if not isinstance(entry, str):
            continue
        pieces = [p for p in re.split(r"\s+to\s+", entry.strip(), flags=re.IGNORECASE)]
        if len(pieces) != 2:
            continue
        start = _parse_month_first(pieces[0])
        end_start = _parse_month_first(pieces[1])
        if start is None or end_start is None:
            continue
        end = _month_last_day_anchor(end_start)
        if min_start is None or start < min_start:
            min_start = start
        if max_end is None or end > max_end:
            max_end = end

    if min_start is None or max_end is None:
        return 0
    return max(0, (max_end - min_start).days)


def classify_quality(trades_in_regime: int, coverage_days: int) -> str:
    """把（成交笔数, 覆盖跨度）映射到质量阶梯。"""
    if trades_in_regime < MIN_TRADES:
        return QUALITY_INSUFFICIENT
    if coverage_days < MIN_COVERAGE_DAYS:
        return QUALITY_MARGINAL
    return QUALITY_ADEQUATE


def evidence_window_end(date_ranges) -> date | None:
    """最新证据窗口的最后一个自然日，或 ``None``。

    每项按 ``"YYYY-MM to YYYY-MM"`` 解析；窗口终点是最晚结束月的月末（月粒度
    区间按月末锚定，见 :func:`_month_last_day_anchor`）。畸形项不贡献任何东西；
    全部解析失败时为 ``None``。
    """
    max_end: date | None = None

    for entry in date_ranges:
        if not isinstance(entry, str):
            continue
        pieces = [p for p in re.split(r"\s+to\s+", entry.strip(), flags=re.IGNORECASE)]
        if len(pieces) != 2:
            continue
        end_start = _parse_month_first(pieces[1])
        if end_start is None:
            continue
        end = _month_last_day_anchor(end_start)
        if max_end is None or end > max_end:
            max_end = end

    return max_end


def evidence_age_days(date_ranges, today: date) -> int | None:
    """最新证据窗口相对 ``today`` 的年龄（天）。

    即 ``today − evidence_window_end``，并夹到 ``>= 0``：月粒度区间按月末锚定，
    结束于当月的窗口可能相对 ``today`` 落在未来 —— 负年龄按 0（最新）报告，
    绝不返回负数。没有任何窗口终点可解析时返回 ``None``（调用方对此 fail-closed）。
    """
    window_end = evidence_window_end(date_ranges)
    if window_end is None:
        return None
    return max(0, (today - window_end).days)


def staleness_days(last_verified: str, today: date) -> int | None:
    """距上次验证的天数；输入畸形时返回 ``None``。

    在每个返回行上给出，但**从不**用于闸门：``staleness_days`` 会让「对未变产物
    的定时刷新」永远把每行刷成 fresh —— 衰减闸门改由 :func:`evidence_age_days`
    驱动。
    """
    if not isinstance(last_verified, str):
        return None
    text = last_verified.strip()
    if not text:
        return None
    try:
        verified = date.fromisoformat(text[:10])
    except ValueError:
        return None
    return max(0, (today - verified).days)


def classify_decay(
    date_ranges,
    today: date,
    aging_days: int = DECAY_AGING_EVIDENCE_AGE_DAYS,
    stale_days: int = DECAY_STALE_EVIDENCE_AGE_DAYS,
) -> str:
    """由证据窗口新鲜度给出衰减判定（纯函数，读取时计算）。

    边界语义：``age >= stale_days`` ⇒ ``stale``，否则 ``age >= aging_days``
    ⇒ ``aging``，否则 ``fresh`` —— 恰好等于阈值时归入更严格的一侧。
    ``date_ranges`` 不可解析/为空时判 ``stale``（fail-closed）：无法定日期窗口的
    证据无法为任何结论背书。
    """
    age = evidence_age_days(date_ranges, today)
    if age is None:
        return DECAY_STALE
    if age >= stale_days:
        return DECAY_STALE
    if age >= aging_days:
        return DECAY_AGING
    return DECAY_FRESH


def decay_warning(decay_status: str, evidence_age_days: int | None) -> str | None:
    """某行的稳定衰减警告串；fresh 行返回 ``None``。

    前缀是固定 token（``stale-evidence:`` / ``aged-evidence:``），天数写在正文里，
    下游可匹配而不必解析散文。stale 且年龄未知（窗口不可解析）仍要警告 ——
    用不可解析的原因代替天数。
    """
    if decay_status == DECAY_STALE:
        if evidence_age_days is None:
            return (
                "stale-evidence: evidence window end is missing or "
                "unparseable, treated as stale fail-closed — re-backtest "
                "over a recent window and refresh before relying on this row"
            )
        return (
            f"stale-evidence: evidence window ended {evidence_age_days} days "
            f"ago (>= {DECAY_STALE_EVIDENCE_AGE_DAYS}-day staleness "
            "threshold) — excluded from default recommendations; re-backtest "
            "over a recent window and refresh to reinstate"
        )
    if decay_status == DECAY_AGING:
        return (
            f"aged-evidence: evidence window ended {evidence_age_days} days "
            f"ago (>= {DECAY_AGING_EVIDENCE_AGE_DAYS}-day aging threshold) — "
            "still queryable, but verify with a fresh backtest before "
            "relying on this row"
        )
    return None


def breakeven_fee_bps(
    gross_return: float,
    trades: int,
    position_size: float | None = None,
) -> float | None:
    """按仓位规模修正的盈亏平衡交易费率（bps）。

    恒等式::

        breakeven_bps = ln(1 + gross_return) / (2 * trades * position_size) * 10_000

    ``position_size`` 为 ``None`` 时按 ``1.0``（满仓）处理。输入不可用时返回
    ``None``（而非一个无意义或无穷的数）：成交笔数 <= 0、收益 <= -100%、
    仓位 <= 0，或任何非有限值。
    """
    s = 1.0 if position_size is None else position_size
    try:
        gross = float(gross_return)
        n_trades = float(trades)
        size = float(s)
    except (TypeError, ValueError):
        return None

    if not (math.isfinite(gross) and math.isfinite(n_trades) and math.isfinite(size)):
        return None
    if n_trades <= 0 or gross <= -1.0 or size <= 0:
        return None

    return math.log(1.0 + gross) / (2.0 * n_trades * size) * 10_000.0


def build_warnings(
    trades_in_regime: int,
    coverage_days: int,
    breakeven: float | None,
    quality: str,
    cost_sensitive: bool,
) -> tuple[str, ...]:
    """证据行的稳定、可机读警告串。

    前缀是固定 token（``insufficient-trades:`` / ``short-coverage:`` /
    ``cost-sensitive:``），下游可直接匹配。只有条件真的成立才发警告。
    """
    warnings: list[str] = []

    if trades_in_regime < MIN_TRADES:
        warnings.append(
            f"insufficient-trades: {trades_in_regime} < {MIN_TRADES} trades in regime"
        )

    if coverage_days < MIN_COVERAGE_DAYS:
        warnings.append(
            f"short-coverage: {coverage_days} days < {MIN_COVERAGE_DAYS} day window"
        )

    if cost_sensitive:
        breakeven_text = (
            f"{breakeven:.2f} bps"
            if isinstance(breakeven, float) and math.isfinite(breakeven)
            else "unknown"
        )
        warnings.append(
            f"cost-sensitive: breakeven {breakeven_text} "
            f"below {COST_SENSITIVE_BREAKEVEN_BPS:.1f} bps threshold"
        )

    return tuple(warnings)


# ---------------------------------------------------------------------------
# 证据闸门（本移植新增：上游在未移植的 facade 里）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceVerdict:
    """一组证据行能否支撑一个推荐（:func:`evidence_verdict` 的返回）。

    Attributes:
        strategy_id: 被评估的策略 id。
        row_count: 传入的行数。
        quality: 最优可用行的质量（adequate / marginal / insufficient）。
        recommendable: 是否可以据此推荐。只有 ``quality == adequate``、
        非成本敏感、阶段属于「已算出结果」、且衰减不是 stale 时才为 True。
        decay: 最优可用行的衰减判定（fresh / aging / stale）。
        regimes: 有可用证据的 regime 元组。
        warnings: 聚合后的稳定警告串（行自带警告 + 衰减警告，去重保序）。
        detail: 一句话原因。
    """

    strategy_id: str
    row_count: int
    quality: str
    recommendable: bool
    decay: str
    regimes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典。"""
        return {
            "strategy_id": self.strategy_id,
            "row_count": self.row_count,
            "quality": self.quality,
            "recommendable": self.recommendable,
            "decay": self.decay,
            "regimes": list(self.regimes),
            "warnings": list(self.warnings),
            "detail": self.detail,
        }


def _dedupe(items: Sequence[str]) -> tuple[str, ...]:
    """去重并保持首次出现顺序。"""
    seen: dict[str, None] = {}
    for item in items:
        if item and item not in seen:
            seen[item] = None
    return tuple(seen)


def evidence_verdict(
    rows: Sequence[EvidenceRow],
    *,
    strategy_id: str | None = None,
    today: date | None = None,
    include_stale: bool = False,
) -> EvidenceVerdict:
    """把一组证据行压缩成一个可推荐性判定（fail-closed）。

    这是上游 ``facade`` 证据闸门的纯函数化版本（facade 未移植）。规则：

    * **空集合绝不给出正面结论**：``row_count == 0`` ⇒ quality=insufficient、
      recommendable=False、decay=stale；
    * 默认剔除 stale 行（``include_stale=True`` 时保留），剔除后若无可用行，
      同样判 insufficient / 不可推荐；
    * 可用行按质量阶梯取最优；只有 ``adequate`` + 非成本敏感 +
      ``evidence_stage`` 属于「已算出结果」阶段（``STAGES_REQUIRING_PROVENANCE``）
      才 recommendable=True —— marginal 永远不构成推荐依据。

    Args:
        rows: 待评估的证据行。
        strategy_id: 覆盖返回值里的策略 id（默认取首行的）。
        today: 计算窗口年龄的基准日；``None`` 用 ``date.today()``。
        include_stale: 是否保留 stale 行参与评估（仅用于展示/排查）。

    Returns:
        :class:`EvidenceVerdict`。
    """
    materialized = list(rows)
    if strategy_id is None:
        strategy_id = materialized[0].strategy_id if materialized else ""

    if not materialized:
        return EvidenceVerdict(
            strategy_id=strategy_id,
            row_count=0,
            quality=QUALITY_INSUFFICIENT,
            recommendable=False,
            decay=DECAY_STALE,
            regimes=(),
            warnings=["no-evidence: no evidence rows for this strategy"],
            detail="空证据集：不能给出任何正面结论（fail-closed）",
        )

    base_day = today or date.today()
    evaluated: list[tuple[EvidenceRow, str, int | None]] = []
    for row in materialized:
        decay = classify_decay(row.date_ranges, base_day)
        evaluated.append((row, decay, evidence_age_days(row.date_ranges, base_day)))

    eligible = [
        item for item in evaluated if include_stale or item[1] != DECAY_STALE
    ]
    warnings: list[str] = []
    for row, decay, age in evaluated:
        warnings.extend(row.warnings)
        decay_msg = decay_warning(decay, age)
        if decay_msg:
            warnings.append(decay_msg)

    if not eligible:
        return EvidenceVerdict(
            strategy_id=strategy_id,
            row_count=len(materialized),
            quality=QUALITY_INSUFFICIENT,
            recommendable=False,
            decay=DECAY_STALE,
            regimes=tuple(sorted({row.regime for row, _, _ in evaluated})),
            warnings=_dedupe(warnings),
            detail="全部证据行均已 stale：默认推荐拒用（include_stale 可查看）",
        )

    # 最优在前：先质量，再衰减新鲜度，最后行序稳定。
    decay_rank = {DECAY_FRESH: 2, DECAY_AGING: 1, DECAY_STALE: 0}
    best_row, best_decay, _ = max(
        eligible,
        key=lambda item: (
            QUALITY_ORDER.get(item[0].evidence_quality, 0),
            decay_rank.get(item[1], 0),
        ),
    )

    quality = best_row.evidence_quality
    stage_ok = best_row.evidence_stage in STAGES_REQUIRING_PROVENANCE
    recommendable = bool(
        quality == QUALITY_ADEQUATE
        and not best_row.cost_sensitive
        and stage_ok
        and best_decay != DECAY_STALE
    )

    reasons: list[str] = []
    if quality != QUALITY_ADEQUATE:
        reasons.append(f"quality={quality}（需 adequate）")
    if best_row.cost_sensitive:
        reasons.append("cost-sensitive")
    if not stage_ok:
        reasons.append(f"evidence_stage={best_row.evidence_stage}（未声明已算出结果）")
    if best_decay == DECAY_STALE:
        reasons.append("decay=stale")

    return EvidenceVerdict(
        strategy_id=strategy_id,
        row_count=len(materialized),
        quality=quality,
        recommendable=recommendable,
        decay=best_decay,
        regimes=tuple(sorted({row.regime for row, _, _ in eligible})),
        warnings=_dedupe(warnings),
        detail=(
            "可推荐"
            if recommendable
            else "不可推荐：" + "、".join(reasons)
        ),
    )


# ---------------------------------------------------------------------------
# SQLite 持久化
# ---------------------------------------------------------------------------

_FLOAT_FIELDS = (
    "position_size",
    "return_in_regime",
    "benchmark_in_regime",
    "excess_in_regime",
    "sharpe_in_regime",
    "max_drawdown_in_regime",
    "breakeven_fee_bps",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_regime_evidence (
    strategy_id            TEXT NOT NULL,
    regime                 TEXT NOT NULL,
    trades_in_regime       INTEGER NOT NULL,
    position_size          REAL,
    return_in_regime       REAL,
    benchmark_in_regime    REAL,
    excess_in_regime       REAL,
    sharpe_in_regime       REAL,
    max_drawdown_in_regime REAL,
    date_ranges            TEXT NOT NULL,
    breakeven_fee_bps      REAL,
    cost_sensitive         INTEGER NOT NULL DEFAULT 0,
    evidence_quality       TEXT NOT NULL,
    warnings               TEXT NOT NULL,
    last_verified          TEXT NOT NULL DEFAULT '',
    evidence_stage         TEXT NOT NULL DEFAULT 'backtest',
    provenance             TEXT NOT NULL DEFAULT '',
    regime_definition      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (strategy_id, regime)
)
"""

#: 必须存在的列；缺任一列的缓存库早于当前 provenance/stage 契约，直接丢弃重建
#: （缓存是可弃的 —— 行只可能来自 harness 重建）。
_REQUIRED_COLUMNS = (
    "strategy_id",
    "regime",
    "trades_in_regime",
    "position_size",
    "return_in_regime",
    "benchmark_in_regime",
    "excess_in_regime",
    "sharpe_in_regime",
    "max_drawdown_in_regime",
    "date_ranges",
    "breakeven_fee_bps",
    "cost_sensitive",
    "evidence_quality",
    "warnings",
    "last_verified",
    "evidence_stage",
    "provenance",
    "regime_definition",
)

_INSERT_SQL = """
INSERT OR REPLACE INTO strategy_regime_evidence (
    strategy_id, regime, trades_in_regime, position_size,
    return_in_regime, benchmark_in_regime, excess_in_regime,
    sharpe_in_regime, max_drawdown_in_regime, date_ranges,
    breakeven_fee_bps, cost_sensitive, evidence_quality, warnings,
    last_verified, evidence_stage, provenance, regime_definition
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _default_db_path() -> Path:
    """默认数据库位置：``<quantlab_home>/strategy_evidence.db``。

    解析发生在调用时而非 import 时（import 期不建目录、不碰文件系统）。
    """
    return evidence_db_path()


def _validate_row_for_write(row: EvidenceRow) -> None:
    """拒绝含 NaN/Inf 或其他不可写入值的行。"""
    if not isinstance(row.trades_in_regime, int) or not math.isfinite(
        row.trades_in_regime
    ):
        raise ValueError(
            f"evidence row {row.strategy_id}/{row.regime}: trades_in_regime must be a finite int"
        )
    for field_name in _FLOAT_FIELDS:
        value = getattr(row, field_name)
        if value is not None and not math.isfinite(value):
            raise ValueError(
                f"evidence row {row.strategy_id}/{row.regime}: "
                f"{field_name} is non-finite ({value!r}); refusing to persist"
            )


class EvidenceStore:
    """(strategy, regime) 证据行的持久库。

    初始为空 —— 不随包携带任何种子数据。行只可能来自在真实回测产物上计算的
    harness（未移植），或显式 ``upsert_rows``。
    """

    TABLE = "strategy_regime_evidence"

    def __init__(self, db_path: str | Path | None = None) -> None:
        """打开（并初始化）证据库。

        Args:
            db_path: 显式数据库文件。``None`` 时用
                ``<quantlab_home>/strategy_evidence.db``
                （``%QUANTLAB_HOME%`` 可覆盖其根目录）。父目录会被创建。
        """
        self.db_path = (
            Path(db_path).expanduser() if db_path is not None else _default_db_path()
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(_SCHEMA)
            self._migrate_stale_schema(conn)

    @staticmethod
    def _migrate_stale_schema(conn) -> None:
        """丢弃并重建早于当前 schema 的缓存库。

        ``CREATE TABLE IF NOT EXISTS`` 从不修改既有表，因此早于 provenance/stage
        列之前写入的库会一直缺少这些列。缓存按契约可弃，诚实做法是丢弃它
        （重建会重新生成每一行）。
        """
        present = {
            record["name"]
            for record in conn.execute(
                f"PRAGMA table_info({EvidenceStore.TABLE})"
            ).fetchall()
        }
        missing = [c for c in _REQUIRED_COLUMNS if c not in present]
        if not missing:
            return
        logger.warning(
            "strategy_discovery cache %s predates columns %s; dropping the "
            "disposable cache so a harness rebuild can repopulate it",
            EvidenceStore.TABLE,
            ", ".join(missing),
        )
        conn.execute(f"DROP TABLE {EvidenceStore.TABLE}")
        conn.execute(_SCHEMA)

    # -- 连接辅助 ------------------------------------------------------------

    @contextmanager
    def _connect(self):
        """产出一条短连接；成功提交，异常回滚。"""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()

    # -- 写入 ----------------------------------------------------------------

    def upsert_rows(self, rows: Sequence[EvidenceRow]) -> int:
        """插入或替换证据行，返回写入行数。

        Raises:
            ValueError: 任一行含 NaN/Inf 数值字段时。
        """
        count = 0
        with self._connect() as conn:
            for row in rows:
                _validate_row_for_write(row)
                conn.execute(
                    _INSERT_SQL,
                    (
                        row.strategy_id,
                        row.regime,
                        row.trades_in_regime,
                        row.position_size,
                        row.return_in_regime,
                        row.benchmark_in_regime,
                        row.excess_in_regime,
                        row.sharpe_in_regime,
                        row.max_drawdown_in_regime,
                        json.dumps(list(row.date_ranges), ensure_ascii=False),
                        row.breakeven_fee_bps,
                        1 if row.cost_sensitive else 0,
                        row.evidence_quality,
                        json.dumps(list(row.warnings), ensure_ascii=False),
                        row.last_verified,
                        row.evidence_stage,
                        row.provenance,
                        row.regime_definition,
                    ),
                )
                count += 1
        return count

    def replace_rows(
        self, rows: Sequence[EvidenceRow], *, strategy_ids: Sequence[str] | None = None
    ) -> int:
        """原子地用 ``rows`` 替换全部证据行。

        给出 ``strategy_ids`` 时只删除这些策略的完整 regime 集，并拒绝作用域外的
        行；否则替换整个缓存。DELETE + INSERT 在**同一个** ``_connect()`` 上下文
        里完成（单事务），任何一处失败都回滚、保留原内容，而不是留下
        「先清空再插入」窗口里崩溃导致的空库。逐行校验与 :meth:`upsert_rows`
        相同，并在 DELETE 之前执行，因此非法行集永远不会碰到表。返回写入行数。

        Raises:
            ValueError: 任一行含 NaN/Inf 数值字段，或行超出替换作用域。
        """
        materialized = list(rows)
        for row in materialized:
            _validate_row_for_write(row)
        count = 0
        with self._connect() as conn:
            if strategy_ids is None:
                conn.execute(f"DELETE FROM {self.TABLE}")
            else:
                if any(row.strategy_id not in strategy_ids for row in materialized):
                    raise ValueError("row outside replacement strategy scope")
                conn.executemany(
                    f"DELETE FROM {self.TABLE} WHERE strategy_id = ?",
                    [(sid,) for sid in strategy_ids],
                )
            for row in materialized:
                conn.execute(
                    _INSERT_SQL,
                    (
                        row.strategy_id,
                        row.regime,
                        row.trades_in_regime,
                        row.position_size,
                        row.return_in_regime,
                        row.benchmark_in_regime,
                        row.excess_in_regime,
                        row.sharpe_in_regime,
                        row.max_drawdown_in_regime,
                        json.dumps(list(row.date_ranges), ensure_ascii=False),
                        row.breakeven_fee_bps,
                        1 if row.cost_sensitive else 0,
                        row.evidence_quality,
                        json.dumps(list(row.warnings), ensure_ascii=False),
                        row.last_verified,
                        row.evidence_stage,
                        row.provenance,
                        row.regime_definition,
                    ),
                )
                count += 1
        return count

    def clear(self) -> None:
        """删除全部证据行（harness 重建时使用）。"""
        with self._connect() as conn:
            conn.execute(f"DELETE FROM {self.TABLE}")

    # -- 读取 ----------------------------------------------------------------

    def get_rows(
        self,
        strategy_id: str | None = None,
        regime: str | None = None,
    ) -> list[EvidenceRow]:
        """读证据行，可过滤，按 (strategy_id, regime) 排序。"""
        clauses: list[str] = []
        params: list[object] = []
        if strategy_id is not None:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        if regime is not None:
            clauses.append("regime = ?")
            params.append(regime)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM {self.TABLE} {where} " "ORDER BY strategy_id, regime"
        ).strip()
        rows: list[EvidenceRow] = []
        with self._connect() as conn:
            for record in conn.execute(sql, params).fetchall():
                row = self._row_from_record(record)
                if row is None:
                    continue
                rows.append(row)
        return rows

    def strategy_ids(self) -> list[str]:
        """有证据的策略 id（去重、排序）。"""
        sql = f"SELECT DISTINCT strategy_id FROM {self.TABLE} ORDER BY strategy_id"
        with self._connect() as conn:
            return [record["strategy_id"] for record in conn.execute(sql).fetchall()]

    def row_count(self) -> int:
        """已存证据行总数。"""
        with self._connect() as conn:
            record = conn.execute(f"SELECT COUNT(*) AS n FROM {self.TABLE}").fetchone()
        return int(record["n"])

    # -- 记录转换 ------------------------------------------------------------

    @staticmethod
    def _row_from_record(record: sqlite3.Row) -> EvidenceRow | None:
        """把数据库记录转回 ``EvidenceRow``。

        regime 不在 ``REGIMES`` 内的记录返回 ``None``。这类行只可能来自外部篡改
        （写路径由 ``EvidenceRow`` 校验 regime）；对「从不编造」的库来说，诚实做法
        是从读取结果中丢弃，而不是映射到某个已记录 regime 上去呈现伪造状态。
        """
        regime = record["regime"]
        if regime not in REGIMES:
            logger.warning(
                "evidence row %s carries unknown regime %r; skipping it "
                "(possible externally tampered evidence database)",
                record["strategy_id"],
                regime,
            )
            return None
        keys = set(record.keys())
        stage = record["evidence_stage"] if "evidence_stage" in keys else "backtest"
        if stage not in EVIDENCE_STAGES:
            logger.warning(
                "evidence row %s carries unknown evidence_stage %r; "
                "skipping it (possible externally tampered evidence database)",
                record["strategy_id"],
                stage,
            )
            return None
        return EvidenceRow(
            strategy_id=record["strategy_id"],
            regime=regime,
            trades_in_regime=int(record["trades_in_regime"]),
            position_size=record["position_size"],
            return_in_regime=record["return_in_regime"],
            benchmark_in_regime=record["benchmark_in_regime"],
            excess_in_regime=record["excess_in_regime"],
            sharpe_in_regime=record["sharpe_in_regime"],
            max_drawdown_in_regime=record["max_drawdown_in_regime"],
            date_ranges=tuple(json.loads(record["date_ranges"] or "[]")),
            breakeven_fee_bps=record["breakeven_fee_bps"],
            cost_sensitive=bool(record["cost_sensitive"]),
            evidence_quality=record["evidence_quality"] or QUALITY_INSUFFICIENT,
            warnings=tuple(json.loads(record["warnings"] or "[]")),
            last_verified=record["last_verified"] or "",
            evidence_stage=stage,
            provenance=(record["provenance"] if "provenance" in keys else "") or "",
            regime_definition=(
                record["regime_definition"] if "regime_definition" in keys else ""
            )
            or "",
        )


__all__ = [
    "BORDERLINE_BREAKEVEN_BPS",
    "BORDERLINE_COVERAGE_BUFFER_DAYS",
    "BORDERLINE_TRADE_BUFFER",
    "COST_SENSITIVE_BREAKEVEN_BPS",
    "DECAY_AGING",
    "DECAY_AGING_EVIDENCE_AGE_DAYS",
    "DECAY_FRESH",
    "DECAY_STALE",
    "DECAY_STALE_EVIDENCE_AGE_DAYS",
    "EVIDENCE_STAGES",
    "EvidenceRow",
    "EvidenceStore",
    "EvidenceVerdict",
    "MIN_COVERAGE_DAYS",
    "MIN_TRADES",
    "QUALITY_ADEQUATE",
    "QUALITY_INSUFFICIENT",
    "QUALITY_MARGINAL",
    "QUALITY_ORDER",
    "REGIMES",
    "STAGES_REQUIRING_PROVENANCE",
    "StrategySummary",
    "breakeven_fee_bps",
    "build_warnings",
    "classify_decay",
    "classify_quality",
    "coverage_days_from_ranges",
    "decay_warning",
    "evidence_age_days",
    "evidence_verdict",
    "evidence_window_end",
    "staleness_days",
]

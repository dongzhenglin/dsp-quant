"""反过拟合 / 泄漏守卫 —— 以及上游那份工具注册守卫（两者同处一个模块）。

**上游事实（必须说清）**：上游 ``strategy_discovery/guard.py`` 并**不是**反过拟合
守卫，它是一个 71 行的「工具注册路由守卫」—— 检查 5 个 discovery 工具是否全部
注册，全部注册时才吐出一段 task-routing 文本，否则吐空串（fail-safe，防止像 #896
那样宣传一个 agent 调不到的工具）。本模块把它**原样**保留在文件后半部分
（``STRATEGY_DISCOVERY_TOOLS`` / ``ROUTING_BLOCK`` / :func:`tools_registered` /
:func:`routing_block`）。

真正的反过拟合能力散在已移植的 ``quantlab.core`` 里（``crossvalidation.
detect_boundary_leakage``、``multipletesting.probability_of_backtest_overfitting``）。
本模块新增的是**把它们装成一道统一闸门**的 :func:`check_artifact` /
:func:`check_split` / :func:`check_overfitting` —— 这是移植新增代码（上游无对应
实现），它把「研究产物能不能进证据链」压成一组稳定、可机读的 flag token。

flag 全名（deck/API 直接消费，字符串常量）：

* ``lookahead-column`` —— 声明/使用的列名或公式指向决策日之后的未来信息；
* ``metric-inconsistent`` —— Sharpe 与（年化收益, 年化波动）不自洽（同一组数字
  不可能同时成立）；
* ``impossible-sharpe-turnover`` —— 声明 Sharpe 与换手率、费用的组合在扣费前
  就超出可信上限（几乎必然是数据泄漏或实现误差）；
* ``split-overlap`` —— 训练集与测试集共享观测，或标签区间跨进测试区间；
* ``embargo-violation`` —— 测试块之后的 embargo 期内仍留有训练样本；
* ``pbo-excessive`` —— CSCV 回测过拟合概率超过阈值（选股规则不比随机好）。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_discovery/guard.py @ 2026-12-06
# 本地适配：文件后半段（STRATEGY_DISCOVERY_TOOLS / ROUTING_BLOCK / tools_registered /
# routing_block）为上游原样保留；前半段的 flag 常量与 check_* 函数是**移植新增**
# （上游无对应实现，能力取自 quantlab.core.crossvalidation / multipletesting）。

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Sequence

# ---------------------------------------------------------------------------
# flag token（稳定、可机读）
# ---------------------------------------------------------------------------

#: 列名/公式把决策日之后的未来信息带了进来。
FLAG_LOOKAHEAD_COLUMN = "lookahead-column"

#: Sharpe 与（年化收益, 年化波动）不自洽。
FLAG_METRIC_INCONSISTENT = "metric-inconsistent"

#: Sharpe + 换手率 + 费用的组合在扣费前就超出可信上限。
FLAG_IMPOSSIBLE_SHARPE_TURNOVER = "impossible-sharpe-turnover"

#: 训练/测试共享观测，或标签区间跨进测试区间。
FLAG_SPLIT_OVERLAP = "split-overlap"

#: 测试块之后的 embargo 期内仍有训练样本。
FLAG_EMBARGO_VIOLATION = "embargo-violation"

#: CSCV 回测过拟合概率超阈。
FLAG_PBO_EXCESSIVE = "pbo-excessive"

#: 全部 flag（顺序即报告顺序）。
FLAGS = (
    FLAG_LOOKAHEAD_COLUMN,
    FLAG_METRIC_INCONSISTENT,
    FLAG_IMPOSSIBLE_SHARPE_TURNOVER,
    FLAG_SPLIT_OVERLAP,
    FLAG_EMBARGO_VIOLATION,
    FLAG_PBO_EXCESSIVE,
)

#: 每个 flag 的一句话释义。
FLAG_DESCRIPTIONS = {
    FLAG_LOOKAHEAD_COLUMN: "列名或公式指向决策日之后的未来信息（前视偏差/标签泄漏）",
    FLAG_METRIC_INCONSISTENT: "Sharpe 与年化收益/波动不自洽，这些数字不可能同时成立",
    FLAG_IMPOSSIBLE_SHARPE_TURNOVER: "Sharpe 与换手率、费用的组合超出扣费前可信上限",
    FLAG_SPLIT_OVERLAP: "训练集与测试集共享观测，或标签区间重叠测试区间",
    FLAG_EMBARGO_VIOLATION: "测试块之后的 embargo 期内仍留有训练样本",
    FLAG_PBO_EXCESSIVE: "CSCV 回测过拟合概率超过阈值，选股规则不比随机好",
}

# ---------------------------------------------------------------------------
# 阈值（全部可在调用时覆盖，默认值是 A 股日频口径的经验判断）
# ---------------------------------------------------------------------------

#: 默认单边交易成本（bps）：佣金 + 印花税 + 冲击成本的合成估计，
#: 与 ``data/fee_schedule`` 的日常口径同量级。仅用于「不可能性」检验，
#: 调用方应以自己的成本假设覆盖它。
DEFAULT_FEE_BPS = 15.0

#: 扣费前（毛）Sharpe 的可信上限。日频 A 股多空策略扣费前 Sharpe 常年超过 6
#: 意味着几乎每笔都对 —— 实证上几乎总是数据泄漏或实现误差（例如用了未来 bar
#: 的 close、或把标签当特征）。这是保守判断，不是上游的常数。
GROSS_SHARPE_CEILING = 6.0

#: Sharpe 恒等式检查的绝对容差。
METRIC_TOLERANCE_ABS = 0.25

#: Sharpe 恒等式检查的相对容差。
METRIC_TOLERANCE_REL = 0.25

#: 默认 CSCV 过拟合概率阈值：> 0.5 表示选股规则比随机更差。
DEFAULT_MAX_PBO = 0.5

#: 默认 CSCV 子集数（需为偶数且 >= 4）。
DEFAULT_CSCV_SPLITS = 8

#: 列名里出现即判为「未来信息」的 token（大小写不敏感，子串匹配）。
_LOOKAHEAD_TOKENS = (
    "forward",
    "fwd",
    "future",
    "lookahead",
    "look_ahead",
    "ahead",
    "oracle",
    "hindsight",
    "t+1",
    "t_plus_1",
    "next_",
    "_next",
    "label_",
    "target_",
    "y_true",
)

#: 公式里把序列向未来平移的写法（``shift(-1)`` / ``REF(-1)`` / ``DELAY(-1)``）。
_FORMULA_LOOKAHEAD = re.compile(r"(?:shift|ref|delay|delta)\s*\(\s*-", re.IGNORECASE)


def looks_forward_looking(column: str) -> bool:
    """列名是否指向决策日之后的未来信息。"""
    token = str(column or "").strip().casefold()
    if not token:
        return False
    return any(marker in token for marker in _LOOKAHEAD_TOKENS)


@dataclass(frozen=True)
class GuardReport:
    """一次守卫检查的结果。

    Attributes:
        clean: 没有任何 flag（``checks`` 为空时也为 True —— 没检查就没发现问题，
            调用方应检查 ``checks`` 是否涵盖了想验的项）。
        flags: 命中的 flag token 元组（**去重**，顺序同 :data:`FLAGS`）。
        details: 每个 flag 对应的可读解释（与 ``flags`` 一一对应；同一 flag 的多个
            命中原因用 ``；`` 合并）。
        checks: 实际执行过的检查名（``columns`` / ``metrics`` / ``turnover`` /
            ``split`` / ``embargo`` / ``pbo``）。
    """

    clean: bool
    flags: tuple[str, ...] = ()
    details: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典。"""
        return {
            "clean": self.clean,
            "flags": list(self.flags),
            "details": list(self.details),
            "checks": list(self.checks),
            "flag_descriptions": {
                flag: FLAG_DESCRIPTIONS.get(flag, "") for flag in self.flags
            },
        }


def _report(
    hits: Sequence[tuple[str, str]], checks: Sequence[str]
) -> GuardReport:
    """按 :data:`FLAGS` 顺序把 (flag, detail) 压成报告。

    同一 flag 的多个命中原因合并成一条 detail（用 ``；`` 分隔），保证
    ``flags`` 与 ``details`` 一一对应且 token 不重复 —— deck/API 可以按 token
    去重展示，而不必处理重复项。
    """
    merged: dict[str, list[str]] = {}
    for hit_flag, detail in hits:
        merged.setdefault(hit_flag, [])
        if detail not in merged[hit_flag]:
            merged[hit_flag].append(detail)
    ordered_flags = tuple(flag for flag in FLAGS if flag in merged)
    return GuardReport(
        clean=not ordered_flags,
        flags=ordered_flags,
        details=tuple("；".join(merged[flag]) for flag in ordered_flags),
        checks=tuple(checks),
    )


def check_artifact(
    *,
    columns: Sequence[str] = (),
    formula: str | None = None,
    sharpe: float | None = None,
    ann_return: float | None = None,
    ann_vol: float | None = None,
    turnover_annual: float | None = None,
    fee_bps: float = DEFAULT_FEE_BPS,
    risk_free: float = 0.0,
    name: str = "",
) -> GuardReport:
    """对一个研究产物/策略声明做反过拟合与泄漏检查。

    三个独立子检查，都可单独触发：

    1. **列/公式前视**（``lookahead-column``）—— 只要有一个 ``columns`` 命中未来
       信息 token（``forward`` / ``fwd`` / ``next_`` / ``label_`` / ``t+1`` …），
       或 ``formula`` 里出现 ``shift(-n)`` 这类向未来平移，即命中。
    2. **指标自洽**（``metric-inconsistent``）—— ``sharpe`` 与
       ``(ann_return - risk_free) / ann_vol`` 必须相等（容差
       ``METRIC_TOLERANCE_ABS`` 与 ``METRIC_TOLERANCE_REL`` 取大者）。三个数
       同时给出时才检查。
    3. **Sharpe × 换手不可能性**（``impossible-sharpe-turnover``）—— 年度换手
       ``turnover_annual`` 与单边成本 ``fee_bps`` 隐含的年化成本拖累为
       ``turnover_annual * fee_bps / 1e4``（占净值比例）；把它折算成 Sharpe 拖累
       （除以 ``ann_vol``，缺失时由 ``ann_return`` 与 ``sharpe`` 反推），
       若 ``sharpe + 拖累 > GROSS_SHARPE_CEILING`` 即命中 —— 这意味着该策略声称
       的毛 Sharpe 超过了可信上限。

    Args:
        columns: 产物声明/使用的列名（因子输入、特征列）。
        formula: 因子/信号公式文本（可选），用于检测向未来平移。
        sharpe: 声明的（净）Sharpe。
        ann_return: 年化收益（小数，``0.18`` 即 +18%）。
        ann_vol: 年化波动（小数）。
        turnover_annual: 年化换手 —— 全年成交名义额 / 平均净值（``6.0`` 即一年
            换手 6 倍）。
        fee_bps: 单边交易成本（bps）。
        risk_free: 无风险利率（小数），Sharpe 恒等式用。
        name: 被检查对象的名字，仅用于 detail 文本。

    Returns:
        :class:`GuardReport`。
    """
    hits: list[tuple[str, str]] = []
    checks: list[str] = []

    if columns or formula:
        checks.append("columns")
        leaked = [c for c in columns if looks_forward_looking(c)]
        if leaked:
            hits.append(
                (
                    FLAG_LOOKAHEAD_COLUMN,
                    f"{name or 'artifact'} 声明了未来信息列 {leaked}："
                    "这些列在决策 bar 上不可知（前视偏差/标签泄漏）",
                )
            )
        if formula and _FORMULA_LOOKAHEAD.search(formula):
            hits.append(
                (
                    FLAG_LOOKAHEAD_COLUMN,
                    f"{name or 'artifact'} 的公式含向未来平移 "
                    f"({formula.strip()[:60]})：负向 shift 即前视偏差",
                )
            )

    if sharpe is not None and ann_return is not None and ann_vol is not None:
        checks.append("metrics")
        if ann_vol <= 0:
            hits.append(
                (
                    FLAG_METRIC_INCONSISTENT,
                    f"{name or 'artifact'} 的年化波动为 {ann_vol}，无法与 Sharpe "
                    f"{sharpe} 并存",
                )
            )
        else:
            implied = (ann_return - risk_free) / ann_vol
            tolerance = max(
                METRIC_TOLERANCE_ABS, METRIC_TOLERANCE_REL * abs(implied)
            )
            if abs(implied - sharpe) > tolerance:
                hits.append(
                    (
                        FLAG_METRIC_INCONSISTENT,
                        f"{name or 'artifact'} 声明 Sharpe={sharpe}，但 "
                        f"({ann_return}-{risk_free})/{ann_vol}={implied:.4f}；"
                        f"容差 {tolerance:.4f}，这组数字不可能同时成立",
                    )
                )

    if sharpe is not None and turnover_annual is not None and turnover_annual > 0:
        checks.append("turnover")
        vol = ann_vol
        if vol is None and ann_return is not None and sharpe:
            # 由 Sharpe 恒等式反推波动：vol = (ann_return - rf) / sharpe。
            implied_vol = (ann_return - risk_free) / sharpe
            vol = implied_vol if implied_vol > 0 else None
        if vol is not None and vol > 0:
            cost_drag = turnover_annual * fee_bps / 1e4
            drag_sharpe = cost_drag / vol
            gross_sharpe = sharpe + drag_sharpe
            if gross_sharpe > GROSS_SHARPE_CEILING:
                hits.append(
                    (
                        FLAG_IMPOSSIBLE_SHARPE_TURNOVER,
                        f"{name or 'artifact'} 声称 Sharpe={sharpe}、年化换手"
                        f"={turnover_annual}x、成本={fee_bps}bps：成本拖累 "
                        f"{cost_drag:.4f}/年 ÷ 波动 {vol:.4f} = Sharpe 拖累 "
                        f"{drag_sharpe:.4f}，反推毛 Sharpe {gross_sharpe:.4f} > "
                        f"可信上限 {GROSS_SHARPE_CEILING}",
                    )
                )

    return _report(hits, checks)


def check_bench_result(
    bench: Any,
    *,
    columns: Sequence[str] = (),
    formula: str | None = None,
    turnover_annual: float | None = None,
    ann_vol: float | None = None,
    fee_bps: float = DEFAULT_FEE_BPS,
    risk_free: float = 0.0,
    name: str = "",
) -> GuardReport:
    """对一条 :class:`~quantlab.strategy.models.BenchResult` 做同样的守卫检查。

    从 ``bench`` 取 ``sharpe`` / ``annual_return``（缺失为 ``None``），其余参数
    语义同 :func:`check_artifact`。``BenchResult`` 不记录波动与换手，因此
    ``ann_vol`` / ``turnover_annual`` 需要调用方补充，缺省时相应子检查自动跳过。
    """
    return check_artifact(
        columns=columns,
        formula=formula,
        sharpe=getattr(bench, "sharpe", None),
        ann_return=getattr(bench, "annual_return", None),
        ann_vol=ann_vol,
        turnover_annual=turnover_annual,
        fee_bps=fee_bps,
        risk_free=risk_free,
        name=name or getattr(bench, "artifact_id", "") or "",
    )


def check_split(
    split: Any,
    *,
    label_end_times: Any = None,
    n_samples: int | None = None,
    embargo_size: int = 0,
) -> GuardReport:
    """审计一个训练/测试切分是否泄漏（复用 ``quantlab.core.crossvalidation``）。

    Args:
        split: ``quantlab.core.crossvalidation.Split``。
        label_end_times: 每个标签的结果窗口结束位置；``None`` 时假定标签在自身
            bar 内结束，只检查共享索引。
        n_samples: 样本总数，仅当 ``label_end_times`` 是长度不同的位置数组时需要。
        embargo_size: 测试块之后应被 embargo 的观测数；> 0 时才检查是否真的执行。

    Returns:
        :class:`GuardReport`，命中 ``split-overlap`` / ``embargo-violation``。
    """
    from quantlab.core.crossvalidation import detect_boundary_leakage

    report = detect_boundary_leakage(
        split,
        label_end_times=label_end_times,
        n_samples=n_samples,
        embargo_size=embargo_size,
    )

    hits: list[tuple[str, str]] = []
    checks: list[str] = ["split"]
    if getattr(report.shared, "size", 0):
        hits.append(
            (
                FLAG_SPLIT_OVERLAP,
                f"训练集与测试集共享观测 {report.shared.tolist()[:10]}："
                "边界差一位（off-by-one）",
            )
        )
    if getattr(report.overlapping, "size", 0):
        hits.append(
            (
                FLAG_SPLIT_OVERLAP,
                f"训练样本的标签区间跨进测试区间 {report.overlapping.tolist()[:10]}："
                "purge 未生效",
            )
        )
    if embargo_size > 0:
        checks.append("embargo")
        if getattr(report.embargo_violations, "size", 0):
            hits.append(
                (
                    FLAG_EMBARGO_VIOLATION,
                    f"测试块之后 embargo={embargo_size} 内仍有训练样本 "
                    f"{report.embargo_violations.tolist()[:10]}",
                )
            )
    return _report(hits, checks)


def check_overfitting(
    performance: Any,
    *,
    n_splits: int = DEFAULT_CSCV_SPLITS,
    max_pbo: float = DEFAULT_MAX_PBO,
) -> GuardReport:
    """跑 CSCV 过拟合诊断（复用 ``quantlab.core.multipletesting``）。

    Args:
        performance: 每列一个策略的收益矩阵（行=观测，列=策略），DataFrame 或
            二维数组。
        n_splits: CSCV 子集数，必须为偶数且 >= 4。
        max_pbo: 过拟合概率阈值；``pbo > max_pbo`` 时命中 ``pbo-excessive``。

    Returns:
        :class:`GuardReport`。若 CSCV 无法计算（策略数不足、样本太短、全部方差
        为零），**不**伪造通过或失败：返回 ``clean=True`` 但 ``checks`` 为空，
        并在 ``details`` 里给出原因，由调用方决定如何处理。
    """
    from quantlab.core.multipletesting import probability_of_backtest_overfitting as pbo

    try:
        result = pbo(performance, n_splits=n_splits)
    except (ValueError, TypeError) as exc:
        return GuardReport(
            clean=True,
            flags=(),
            details=(f"CSCV 不可计算，未做该检查：{exc}",),
            checks=(),
        )
    if result.pbo > max_pbo:
        return _report(
            [
                (
                    FLAG_PBO_EXCESSIVE,
                    f"CSCV PBO={result.pbo:.4f} > {max_pbo}："
                    "样本内选出的最优策略在样本外常落到中位数以下（选股规则不比随机好）",
                )
            ],
            ["pbo"],
        )
    return _report([], ["pbo"])


# ---------------------------------------------------------------------------
# 上游原样：策略发现工具注册 / 路由守卫
# ---------------------------------------------------------------------------

#: 路由文本宣传的发现类工具：3 个只读查询 + refresh 与 adaptation 两个写入工具。
#: 五者全部注册后才吐出任何路由文本（原子宣传）。
STRATEGY_DISCOVERY_TOOLS = (
    "list_strategies",
    "query_strategies",
    "get_strategy_evidence",
    "refresh_strategy_evidence",
    "adapt_strategy",
)

ROUTING_BLOCK: str = """**Strategy Discovery** — user asks what strategies exist, which fit a market regime (bear/bull/structural), or what state registered strategies are in:
1. `list_strategies()` — unified catalog across Alpha Zoo + SDM store
2. `query_strategies(regime=...)` — evidence-gated per-regime results; report trades, date coverage, breakeven and warnings verbatim; NEVER present insufficient or marginal evidence as a recommendation
3. `get_strategy_evidence(strategy_id=...)` — full per-regime evidence breakdown
4. `refresh_strategy_evidence(manifest_path=...)` — after re-backtesting a strategy, rebuild the disposable evidence cache from the new run artifacts so its evidence rows repopulate
5. `adapt_strategy(strategy_id=..., name=..., universe=..., config=...)` — prepare a child from adequate fresh parent evidence, load strategy-generate, write its own code, backtest in its assigned directory, then refresh only the child with scope="strategies". Signal/entry/exit definitions stay fixed; NEVER inherit parent performance.
Never recommend a strategy whose supporting regime evidence is missing or insufficient."""


def tools_registered(registry: Any) -> bool:
    """当 *registry* 中存在全部发现类工具时返回 True。

    接受任何「像注册表」的对象：优先用 ``registry.has(name)``，否则查
    ``registry._tools`` 的成员关系。任何异常都按「未注册」处理，使提示词装配
    永远不会在这里崩溃。
    """
    try:
        has = getattr(registry, "has", None)
        if callable(has):
            return all(bool(has(name)) for name in STRATEGY_DISCOVERY_TOOLS)
        tools = getattr(registry, "_tools", {})
        return all(name in tools for name in STRATEGY_DISCOVERY_TOOLS)
    except Exception:  # noqa: BLE001 — fail-safe 省略，绝不抛
        return False


def routing_block(registry: Any) -> str:
    """要拼进 Task-Routing 段的路由文本。

    仅当 :data:`STRATEGY_DISCOVERY_TOOLS` 中**每个**工具都已注册时返回
    :data:`ROUTING_BLOCK`，否则返回 ``""``。永不抛异常 —— 半接线的注册表
    只是不产生路由文本。
    """
    try:
        if tools_registered(registry):
            return ROUTING_BLOCK
        return ""
    except Exception:  # noqa: BLE001 — fail-safe 省略，绝不抛
        return ""


__all__ = [
    "DEFAULT_CSCV_SPLITS",
    "DEFAULT_FEE_BPS",
    "DEFAULT_MAX_PBO",
    "FLAGS",
    "FLAG_DESCRIPTIONS",
    "FLAG_EMBARGO_VIOLATION",
    "FLAG_IMPOSSIBLE_SHARPE_TURNOVER",
    "FLAG_LOOKAHEAD_COLUMN",
    "FLAG_METRIC_INCONSISTENT",
    "FLAG_PBO_EXCESSIVE",
    "FLAG_SPLIT_OVERLAP",
    "GROSS_SHARPE_CEILING",
    "GuardReport",
    "METRIC_TOLERANCE_ABS",
    "METRIC_TOLERANCE_REL",
    "ROUTING_BLOCK",
    "STRATEGY_DISCOVERY_TOOLS",
    "check_artifact",
    "check_bench_result",
    "check_overfitting",
    "check_split",
    "looks_forward_looking",
    "routing_block",
    "tools_registered",
]

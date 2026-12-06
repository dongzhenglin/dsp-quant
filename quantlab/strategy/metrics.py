"""基线/近期衰减指标计算（供衰减扫描与状态查询共用）。

把一个按时间升序或降序排列的 bench-history 列表，压成「基线窗口 vs 近期窗口」
的 IC / Sharpe 对比指标。上游把两个窗口长度硬编码为 5，本移植提为参数
``horizon``（**衰减视野**），默认值仍为 5 —— 默认行为与上游逐位一致。

视野语义（selftest 逐条断言）：

* ``horizon`` 是**每个窗口的观测条数**：基线取最旧的 ``horizon`` 条，近期取最新的
  ``horizon`` 条；
* 只有总数 ``>= 2 * horizon`` 时两个窗口才互不重叠，此时才计算比值
  （``ic_ratio`` / ``sharpe_ratio``）；观测不足时比值留 ``None``，由调用方
  降级到绝对指标或报告数据不足；
* ``horizon`` 越小 → 近期窗口越短 → 对近期衰减越敏感（更快给出更差的判定）；
  ``horizon`` 越大 → 越平滑 → 只承认持续的衰减。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/metrics.py @ 2026-12-06
# 本地适配：基线/近期窗口长度由硬编码 5 提为 horizon 参数（默认 5，行为不变）；
# 全部用纯 Python，不依赖 pandas（PORTING.md 第 4 条的 pandas 口径在此层无触点）。

from __future__ import annotations

from math import isfinite
from typing import Any, Sequence

#: 基线窗口与近期窗口的默认观测条数（上游硬编码值）。
DEFAULT_HORIZON = 5

#: 计算任何指标所需的最少有限观测条数（上游硬编码值）。
MIN_OBSERVATIONS = 3

_DECAY_INPUT_KEYS = (
    "ic_ratio",
    "rolling_ir",
    "ic_positive_ratio",
    "sharpe_ratio",
    "rolling_sharpe",
)

#: 会随时间度量制品的 bench 类型。``manual`` 记录临时重跑，排除在衰减之外，
#: 以免它移动基线。
DECAY_BENCH_TYPES = ("initial", "periodic")

#: :func:`compute_decay_metrics` 返回的全部键。
DECAY_METRIC_KEYS = (
    "baseline_ic_mean",
    "rolling_ic_mean",
    "ic_ratio",
    "rolling_ir",
    "ic_positive_ratio",
    "rolling_sharpe",
    "baseline_sharpe",
    "sharpe_ratio",
)


def has_decay_inputs(metrics: dict[str, float | None]) -> bool:
    """至少有一个 ``evaluate_decay`` 输入指标可用时返回 True。

    全为 ``None`` 时 ``DecayEvaluator.evaluate_decay`` 会默认返回 HEALTHY ——
    这种情况下调用方应报告 ``insufficient_data``，而不是健康的结论。
    """
    return any(metrics.get(key) is not None for key in _DECAY_INPUT_KEYS)


def decay_inputs(metrics: dict[str, float | None]) -> dict[str, float | None]:
    """把衰减指标转成 ``DecayEvaluator.evaluate_decay`` 的关键字参数。

    策略在与自身基线比较（``sharpe_ratio``）时，前提是两个窗口互不重叠且基线
    为正 —— 与因子的 ``ic_ratio`` 同理。否则退回绝对 rolling Sharpe，这样
    「一直亏钱」的策略仍然读作 CRITICAL。

    Args:
        metrics: :func:`compute_decay_metrics` 的输出。

    Returns:
        可直接展开给 ``evaluate_decay`` / ``evaluate_and_transition`` 的字典。
    """
    sharpe_ratio = metrics.get("sharpe_ratio")
    return {
        "ic_ratio": metrics.get("ic_ratio"),
        "ir": metrics.get("rolling_ir"),
        "ic_positive_ratio": metrics.get("ic_positive_ratio"),
        "sharpe_ratio": sharpe_ratio,
        "sharpe": None if sharpe_ratio is not None else metrics.get("rolling_sharpe"),
    }


def compute_decay_metrics(
    bench_history: Sequence[Any],
    *,
    horizon: int = DEFAULT_HORIZON,
) -> dict[str, float | None]:
    """从 bench-history 计算基线与近期指标。

    因子制品用 ``ic_mean`` 计算基线/近期 IC 指标；策略制品用 ``sharpe`` 计算
    滚动 Sharpe。``bench_history`` 期望是**最新在前**（store 的返回顺序），函数
    内部会翻转为时间升序后再计算。

    Args:
        bench_history: ``BenchResult`` 序列（最新在前）；只读取 ``ic_mean`` /
            ``sharpe`` 两个字段，任何带同名属性的对象亦可。
        horizon: 衰减视野 —— 基线窗口与近期窗口各取多少条观测。默认 5 与上游
            一致；越小越敏感，越大越平滑（见模块 docstring）。

    Returns:
        含 :data:`DECAY_METRIC_KEYS` 全部键的字典。数据不足（少于
        ``max(MIN_OBSERVATIONS, 2*horizon)`` 条有限观测）时值为 ``None``。
        NaN 与无穷按缺失处理，等价于 ``None``。
    """
    result: dict[str, float | None] = dict.fromkeys(DECAY_METRIC_KEYS, None)

    chronological = list(reversed(list(bench_history)))

    ic_values = [
        r.ic_mean
        for r in chronological
        if r.ic_mean is not None and isfinite(r.ic_mean)
    ]
    sharpe_values = [
        r.sharpe for r in chronological if r.sharpe is not None and isfinite(r.sharpe)
    ]

    has_ic = len(ic_values) >= MIN_OBSERVATIONS
    has_sharpe = len(sharpe_values) >= MIN_OBSERVATIONS

    if has_ic:
        baseline_ics = ic_values[:horizon]
        rolling_ics = ic_values[-horizon:]

        baseline_mean = sum(baseline_ics) / len(baseline_ics)
        rolling_mean = sum(rolling_ics) / len(rolling_ics)

        result["baseline_ic_mean"] = round(baseline_mean, 6)
        result["rolling_ic_mean"] = round(rolling_mean, 6)

        # baseline_ics 与 rolling_ics 分别是最旧/最新的 horizon 条，少于
        # 2*horizon 条时会共享观测（3~horizon 条时完全相同，horizon+1~2*horizon-1
        # 条时重叠会稀释被测变化）。因此先要求窗口互不重叠再比较。
        # 用 baseline_mean > 0 而不是 != 0：基线为负时负除负得正，rolling IC
        # 变得更负（真实衰减）反而会算出一个大 ic_ratio，被阈值读成改善。
        if baseline_mean > 0 and len(ic_values) >= len(baseline_ics) + len(rolling_ics):
            result["ic_ratio"] = round(rolling_mean / baseline_mean, 4)

        if len(rolling_ics) > 1:
            mean_r = sum(rolling_ics) / len(rolling_ics)
            var_r = sum((x - mean_r) ** 2 for x in rolling_ics) / (len(rolling_ics) - 1)
            std_r = var_r**0.5
            if std_r > 0:
                result["rolling_ir"] = round(mean_r / std_r, 4)

        positive_count = sum(1 for v in ic_values if v > 0)
        result["ic_positive_ratio"] = round(positive_count / len(ic_values), 4)

    if has_sharpe:
        baseline_sharpes = sharpe_values[:horizon]
        rolling_sharpes = sharpe_values[-horizon:]
        baseline_sharpe = sum(baseline_sharpes) / len(baseline_sharpes)
        rolling_sharpe = sum(rolling_sharpes) / len(rolling_sharpes)
        result["baseline_sharpe"] = round(baseline_sharpe, 6)
        result["rolling_sharpe"] = round(rolling_sharpe, 6)
        # 与 ic_ratio 同样的两道护栏：窗口互不重叠 + 基线为正。
        if baseline_sharpe > 0 and len(sharpe_values) >= len(baseline_sharpes) + len(
            rolling_sharpes
        ):
            result["sharpe_ratio"] = round(rolling_sharpe / baseline_sharpe, 4)

    return result


__all__ = [
    "DECAY_BENCH_TYPES",
    "DECAY_METRIC_KEYS",
    "DEFAULT_HORIZON",
    "MIN_OBSERVATIONS",
    "compute_decay_metrics",
    "decay_inputs",
    "has_decay_inputs",
]

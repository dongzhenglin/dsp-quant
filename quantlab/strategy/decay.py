"""衰减状态机 —— 评估因子/策略健康度的纯逻辑。

这是上游的**头号特性**：把某个策略近期的 Sharpe（或因子近期 IC）与它**自己的
基线**比较，得出衰减判定（healthy / warning / decayed / critical），并推出生命周期
状态迁移（active → monitoring → decayed → disabled，或 monitoring → active 恢复）。

纯逻辑：无 IO、无数据库、无当前时间。喂指标，出决策。

判定口径（全部可用 :class:`DecayThresholds` 覆盖）：

* ``_classify`` 用三个降序阈值把单个指标压成信号；
* 多个指标同时给出时取**最差**信号（最悲观者胜）；
* 没有任何指标时返回 HEALTHY，但这是「无输入」的兜底 —— 调用方应改用
  :func:`evaluate_strategy_decay`，它会用 ``sufficient_data=False`` 显式报告
  ``insufficient_data``，不会把空数据读成健康。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/decay.py @ 2026-12-06
# 本地适配：新增 evaluate_strategy_decay / DecayVerdict（metrics → 判定的一站式
# 入口，上游把这段编排散在 tool 层）；其余与上游逐行为一致。

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from quantlab.strategy.metrics import (
    DEFAULT_HORIZON,
    compute_decay_metrics,
    decay_inputs,
    has_decay_inputs,
)
from quantlab.strategy.models import (
    ArtifactStatus,
    DecaySignal,
)

#: 数据不足时报告的判定标签（不属于 DecaySignal 的四个正式标签）。
INSUFFICIENT_DATA = "insufficient_data"


@dataclass(frozen=True)
class DecayThresholds:
    """衰减评估的可配置阈值。"""

    # IC 比值（rolling / baseline）阈值
    ic_ratio_healthy: float = 0.7
    ic_ratio_warning: float = 0.5
    ic_ratio_decayed: float = 0.3

    # IR（滚动窗口）阈值
    ir_healthy: float = 1.0
    ir_warning: float = 0.5
    ir_decayed: float = 0.1

    # IC 为正比例阈值
    ic_pos_ratio_healthy: float = 0.55
    ic_pos_ratio_warning: float = 0.45
    ic_pos_ratio_decayed: float = 0.35

    # Sharpe 比值（rolling / baseline）阈值，用于策略
    sharpe_ratio_healthy: float = 0.7
    sharpe_ratio_warning: float = 0.5
    sharpe_ratio_decayed: float = 0.3

    # Sharpe 绝对值阈值，只在没有 sharpe_ratio 时使用
    sharpe_healthy: float = 1.0
    sharpe_warning: float = 0.5
    sharpe_decayed: float = 0.0

    # 状态迁移所需的连续信号计数
    warnings_for_monitoring: int = 3  # active → monitoring
    warnings_for_decayed: int = 2  # monitoring → decayed（额外的条数）
    critical_for_disabled: int = 3  # decayed → disabled


#: 由好到差的反向排序，用于取最差信号
_SIGNAL_ORDER: list[DecaySignal] = [
    DecaySignal.CRITICAL,
    DecaySignal.DECAYED,
    DecaySignal.WARNING,
    DecaySignal.HEALTHY,
]

#: 全部正式判定标签（字符串形式，deck/API 直接消费）。顺序为最差→最好
#: （critical / decayed / warning / healthy），与 ``_SIGNAL_ORDER`` 一致。
DECAY_LABELS = tuple(signal.value for signal in _SIGNAL_ORDER)


def _worst(a: DecaySignal, b: DecaySignal) -> DecaySignal:
    """返回两个信号中更差的一个。"""
    return a if _SIGNAL_ORDER.index(a) <= _SIGNAL_ORDER.index(b) else b


def _classify(
    value: float,
    healthy: float,
    warning: float,
    decayed: float,
) -> DecaySignal:
    """按三个降序阈值对单个指标分类。

    阈值按高→低排列（healthy > warning > decayed）。大于等于 ``healthy`` 为
    HEALTHY；介于 healthy 与 warning 之间为 WARNING；介于 warning 与 decayed
    之间为 DECAYED；低于 decayed 为 CRITICAL。
    """
    if value >= healthy:
        return DecaySignal.HEALTHY
    if value >= warning:
        return DecaySignal.WARNING
    if value >= decayed:
        return DecaySignal.DECAYED
    return DecaySignal.CRITICAL


@dataclass(frozen=True)
class DecayVerdict:
    """一次衰减评估的完整结论（:func:`evaluate_strategy_decay` 的返回）。

    Attributes:
        signal: 判定信号；数据不足时为 None（标签见 ``label``）。
        label: 字符串判定标签 —— ``healthy`` / ``warning`` / ``decayed`` /
            ``critical`` / ``insufficient_data``。
        new_status: 建议的生命周期迁移目标；无需迁移为 None。
        metrics: :func:`quantlab.strategy.metrics.compute_decay_metrics` 的原始输出。
        sufficient_data: 是否至少有 1 个可用的衰减输入指标。
        horizon: 本次评估使用的衰减视野（每个窗口的观测条数）。
        detail: 人类可读的一句话解释。
    """

    signal: DecaySignal | None
    label: str
    new_status: ArtifactStatus | None
    metrics: dict[str, float | None] = field(default_factory=dict)
    sufficient_data: bool = True
    horizon: int = DEFAULT_HORIZON
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典（枚举取 ``.value``）。"""
        return {
            "signal": self.signal.value if self.signal else None,
            "label": self.label,
            "new_status": self.new_status.value if self.new_status else None,
            "metrics": dict(self.metrics),
            "sufficient_data": self.sufficient_data,
            "horizon": self.horizon,
            "detail": self.detail,
        }


class DecayEvaluator:
    """评估因子/策略健康度并决定状态迁移。纯逻辑，无 IO、无数据库。"""

    def __init__(self, thresholds: DecayThresholds | None = None) -> None:
        self._t = thresholds or DecayThresholds()

    @property
    def thresholds(self) -> DecayThresholds:
        """当前生效的阈值（只读）。"""
        return self._t

    def evaluate_decay(
        self,
        *,
        ic_ratio: float | None = None,
        ir: float | None = None,
        ic_positive_ratio: float | None = None,
        sharpe_ratio: float | None = None,
        sharpe: float | None = None,
    ) -> DecaySignal:
        """评估单组指标并返回衰减信号（多指标取最差）。

        因子：用 ``ic_ratio`` / ``ir`` / ``ic_positive_ratio``。
        策略：用 ``sharpe_ratio``，无法做基线比较时用绝对 ``sharpe``
        （见 ``metrics.decay_inputs``）。

        Args:
            ic_ratio: rolling_ic_mean / baseline_ic_mean（因子健康度）。
            ir: 滚动窗口 Information Ratio。
            ic_positive_ratio: IC 为正的期数占比。
            sharpe_ratio: rolling_sharpe / baseline_sharpe（策略健康度）。
            sharpe: 绝对滚动 Sharpe（策略健康度）。

        Returns:
            DecaySignal: HEALTHY / WARNING / DECAYED / CRITICAL。
        """
        signals: list[DecaySignal] = []

        if ic_ratio is not None:
            signals.append(
                _classify(
                    ic_ratio,
                    self._t.ic_ratio_healthy,
                    self._t.ic_ratio_warning,
                    self._t.ic_ratio_decayed,
                )
            )

        if ir is not None:
            signals.append(
                _classify(
                    ir,
                    self._t.ir_healthy,
                    self._t.ir_warning,
                    self._t.ir_decayed,
                )
            )

        if ic_positive_ratio is not None:
            signals.append(
                _classify(
                    ic_positive_ratio,
                    self._t.ic_pos_ratio_healthy,
                    self._t.ic_pos_ratio_warning,
                    self._t.ic_pos_ratio_decayed,
                )
            )

        if sharpe_ratio is not None:
            signals.append(
                _classify(
                    sharpe_ratio,
                    self._t.sharpe_ratio_healthy,
                    self._t.sharpe_ratio_warning,
                    self._t.sharpe_ratio_decayed,
                )
            )

        if sharpe is not None:
            signals.append(
                _classify(
                    sharpe,
                    self._t.sharpe_healthy,
                    self._t.sharpe_warning,
                    self._t.sharpe_decayed,
                )
            )

        if not signals:
            return DecaySignal.HEALTHY

        result = signals[0]
        for s in signals[1:]:
            result = _worst(result, s)
        return result

    def should_transition(
        self,
        current_status: ArtifactStatus,
        consecutive_signals: Sequence[DecaySignal],
    ) -> ArtifactStatus | None:
        """判断是否应发生状态迁移。

        Args:
            current_status: 当前制品状态。
            consecutive_signals: 最近的衰减信号（最新在最后）。

        Returns:
            需要迁移时返回新的 ArtifactStatus，否则 None。

        迁移规则：
        - active → monitoring：WARNING 或更差，连续 ``warnings_for_monitoring`` 次。
        - monitoring → decayed：DECAYED 或更差，连续 ``warnings_for_decayed`` 次。
        - monitoring → active：HEALTHY 出现 1 次（恢复）。
        - decayed → disabled：CRITICAL，连续 ``critical_for_disabled`` 次。
        """
        if not consecutive_signals:
            return None

        if current_status == ArtifactStatus.ACTIVE:
            return self._check_active_to_monitoring(consecutive_signals)

        if current_status == ArtifactStatus.MONITORING:
            return self._check_monitoring_transition(consecutive_signals)

        if current_status == ArtifactStatus.DECAYED:
            return self._check_decayed_to_disabled(consecutive_signals)

        return None

    def _check_active_to_monitoring(
        self, signals: Sequence[DecaySignal]
    ) -> ArtifactStatus | None:
        """active → monitoring：WARNING 及以上连续 ``warnings_for_monitoring`` 次。"""
        needed = self._t.warnings_for_monitoring
        tail = list(signals[-needed:]) if len(signals) >= needed else list(signals)
        if len(tail) < needed:
            return None
        if all(s != DecaySignal.HEALTHY for s in tail):
            return ArtifactStatus.MONITORING
        return None

    def _check_monitoring_transition(
        self, signals: Sequence[DecaySignal]
    ) -> ArtifactStatus | None:
        """monitoring → active（恢复）或 monitoring → decayed。"""
        latest = signals[-1]

        # 恢复：出现一次 HEALTHY
        if latest == DecaySignal.HEALTHY:
            return ArtifactStatus.ACTIVE

        # 衰减：DECAYED 或更差连续 ``warnings_for_decayed`` 次
        needed = self._t.warnings_for_decayed
        tail = list(signals[-needed:]) if len(signals) >= needed else list(signals)
        if len(tail) < needed:
            return None
        if all(s in (DecaySignal.DECAYED, DecaySignal.CRITICAL) for s in tail):
            return ArtifactStatus.DECAYED
        return None

    def _check_decayed_to_disabled(
        self, signals: Sequence[DecaySignal]
    ) -> ArtifactStatus | None:
        """decayed → disabled：CRITICAL 连续 ``critical_for_disabled`` 次。"""
        needed = self._t.critical_for_disabled
        tail = list(signals[-needed:]) if len(signals) >= needed else list(signals)
        if len(tail) < needed:
            return None
        if all(s == DecaySignal.CRITICAL for s in tail):
            return ArtifactStatus.DISABLED
        return None

    def evaluate_and_transition(
        self,
        current_status: ArtifactStatus,
        *,
        ic_ratio: float | None = None,
        ir: float | None = None,
        ic_positive_ratio: float | None = None,
        sharpe_ratio: float | None = None,
        sharpe: float | None = None,
        prior_signals: Sequence[DecaySignal] | None = None,
    ) -> tuple[DecaySignal, ArtifactStatus | None]:
        """一站式：评估指标并给出迁移建议。

        Args:
            current_status: 当前制品状态。
            ic_ratio: rolling_ic_mean / baseline_ic_mean。
            ir: 滚动窗口 Information Ratio。
            ic_positive_ratio: IC 为正的期数占比。
            sharpe_ratio: rolling_sharpe / baseline_sharpe。
            sharpe: 绝对滚动 Sharpe。
            prior_signals: 此前累积的信号（新信号追加在后）。

        Returns:
            ``(decay_signal, new_status_or_None)``。
        """
        signal = self.evaluate_decay(
            ic_ratio=ic_ratio,
            ir=ir,
            ic_positive_ratio=ic_positive_ratio,
            sharpe_ratio=sharpe_ratio,
            sharpe=sharpe,
        )
        history = list(prior_signals or [])
        history.append(signal)
        new_status = self.should_transition(current_status, history)
        return signal, new_status


def evaluate_strategy_decay(
    bench_history: Sequence[Any],
    *,
    horizon: int = DEFAULT_HORIZON,
    thresholds: DecayThresholds | None = None,
    current_status: ArtifactStatus = ArtifactStatus.ACTIVE,
    prior_signals: Sequence[DecaySignal] | None = None,
) -> DecayVerdict:
    """从 bench-history 直接给出衰减判定（本移植新增的一站式入口）。

    流程：``compute_decay_metrics(horizon=...)`` → ``decay_inputs`` →
    ``DecayEvaluator.evaluate_and_transition``。数据不足时**不**返回 HEALTHY，
    而是 ``label="insufficient_data"``、``signal=None``，避免把「没有数据」
    读成「健康」。

    Args:
        bench_history: ``BenchResult`` 序列，**最新在前**（store 的返回顺序）。
        horizon: 衰减视野 —— 基线/近期窗口各取多少条观测。默认 5（上游硬编码
            值）。越小越敏感、越大越平滑。
        thresholds: 自定义阈值；None 用 :class:`DecayThresholds` 默认值。
        current_status: 当前生命周期状态，用于给出迁移建议。
        prior_signals: 此前累积的信号（新信号追加在后）。

    Returns:
        :class:`DecayVerdict`。
    """
    metrics = compute_decay_metrics(bench_history, horizon=horizon)
    inputs = decay_inputs(metrics)
    evaluator = DecayEvaluator(thresholds)
    sufficient = has_decay_inputs(inputs)

    if not sufficient:
        return DecayVerdict(
            signal=None,
            label=INSUFFICIENT_DATA,
            new_status=None,
            metrics=metrics,
            sufficient_data=False,
            horizon=horizon,
            detail=(
                f"观测不足：需要 >= {max(2 * horizon, 3)} 条互不重叠的有限观测"
                "（或基线需为正）才能判定衰减"
            ),
        )

    signal, new_status = evaluator.evaluate_and_transition(
        current_status, prior_signals=prior_signals, **inputs
    )
    return DecayVerdict(
        signal=signal,
        label=signal.value,
        new_status=new_status,
        metrics=metrics,
        sufficient_data=True,
        horizon=horizon,
        detail=(
            f"horizon={horizon} 判定 {signal.value}："
            f"baseline_sharpe={metrics.get('baseline_sharpe')} "
            f"rolling_sharpe={metrics.get('rolling_sharpe')} "
            f"sharpe_ratio={metrics.get('sharpe_ratio')}"
        ),
    )


__all__ = [
    "DECAY_LABELS",
    "INSUFFICIENT_DATA",
    "DecayEvaluator",
    "DecayThresholds",
    "DecayVerdict",
    "evaluate_strategy_decay",
]

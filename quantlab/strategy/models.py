"""策略/因子研究制品的数据模型与模型治理校验。

本模块是策略库的**纯数据层**：无 IO、无 ``datetime.now()``、无数据库句柄。
包含：

* 枚举：制品类型/生命周期/衰减信号/回测分类/模型分级/验证状态；
* 三个冻结 dataclass：:class:`Artifact`、:class:`BenchResult`、:class:`DecaySnapshot`；
* 模型治理纯函数：四眼原则检测、验证状态机、注册必填项校验。

时间戳（含 ``validation_date``）一律由调用方提供，与 ``created_at`` /
``updated_at`` 同约定，方便回测/测试确定性复现。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/models.py @ 2026-12-06

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ArtifactType(str, Enum):
    """研究制品类型。"""

    FACTOR = "factor"
    STRATEGY = "strategy"


class ArtifactStatus(str, Enum):
    """研究制品生命周期状态。"""

    CREATED = "created"
    BENCHING = "benching"
    ACTIVE = "active"
    MONITORING = "monitoring"
    DECAYED = "decayed"
    DISABLED = "disabled"


class DecaySignal(str, Enum):
    """制品的衰减健康信号。"""

    HEALTHY = "healthy"
    WARNING = "warning"
    DECAYED = "decayed"
    CRITICAL = "critical"


class BenchCategory(str, Enum):
    """回测评估分类。"""

    ALIVE = "alive"
    REVERSED = "reversed"
    DEAD = "dead"
    CONFIRMED_ALIVE = "confirmed_alive"
    NOISE = "noise"


class ModelTier(str, Enum):
    """模型重要性/风险分级 —— 决定所需验证强度。

    对应银行模型风险管理（如 SR 11-7）的分级：级别越高，越需要独立验证
    才能置为 ``ValidationStatus.APPROVED``。
    """

    TIER_1_CRITICAL = "tier_1_critical"
    TIER_2_SIGNIFICANT = "tier_2_significant"
    TIER_3_LIMITED = "tier_3_limited"


class ValidationStatus(str, Enum):
    """已注册模型的独立验证生命周期。

    预期推进路径::

        UNVALIDATED -> IN_VALIDATION -> VALIDATED -> APPROVED
                                                   \\-> REJECTED

    ``APPROVED`` 只能从 ``VALIDATED``（或已 ``APPROVED``，幂等重申）到达，
    见 :func:`validate_validation_status_transition`。未经验证的模型永远不能
    被标记为已批准。
    """

    UNVALIDATED = "unvalidated"
    IN_VALIDATION = "in_validation"
    VALIDATED = "validated"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Artifact:
    """已持久化的研究制品记录。"""

    id: str
    type: ArtifactType
    name: str
    universe: str
    source_paper: str | None = None
    source_url: str | None = None
    # 因子专用
    formula_latex: str | None = None
    theme: tuple[str, ...] = ()
    columns_required: tuple[str, ...] = ()
    #: 衰减视野（观测条数语义见 ``metrics.compute_decay_metrics``）。上游
    #: 仅持久化该字段、纯衰减逻辑不使用它；本移植保持同一语义（不做隐式
    #: 放大），实际窗口以 ``compute_decay_metrics(horizon=...)`` 为准。
    decay_horizon: int = 20
    # 策略专用
    signal_definition: str | None = None
    entry_rules: str | None = None
    exit_rules: str | None = None
    position_sizing: str | None = None
    # 通用
    signal_engine_path: str | None = None
    run_dir: str | None = None
    hypothesis_id: str | None = None
    #: 由另一策略派生时指向父制品 id。
    derived_from: str | None = None
    # 生命周期
    status: ArtifactStatus = ArtifactStatus.CREATED
    created_at: str = ""
    updated_at: str = ""
    disabled_at: str | None = None
    disabled_reason: str | None = None
    # 模型治理（上游 2026-08-06）：把每个制品表达为一个可注册模型 ——
    # 谁开发/谁拥有/谁独立验证/谁签批、什么版本、什么重要性分级、声明的
    # 用途、已知局限。全部可选，保证此前的裸构造继续可用。需要完整治理
    # 强度时用 validate_model_registration / validate_validation_status_transition。
    developer: str | None = None
    owner: str | None = None
    validator: str | None = None
    approver: str | None = None
    model_version: str | None = None
    artifact_version: str | None = None
    model_tier: ModelTier | None = None
    intended_use: str | None = None
    limitations: str | None = None
    validation_status: ValidationStatus = ValidationStatus.UNVALIDATED
    validation_date: str | None = None


#: ``bench_history`` 表接受的 bench 类型。
BENCH_TYPES = ("initial", "periodic", "manual")


@dataclass(frozen=True)
class BenchResult:
    """制品的单次回测结果。"""

    id: int | None = None
    artifact_id: str = ""
    bench_type: str = "initial"
    # 因子指标
    ic_mean: float | None = None
    ic_std: float | None = None
    ir: float | None = None
    ic_positive_ratio: float | None = None
    t_stat: float | None = None
    # 策略指标
    sharpe: float | None = None
    annual_return: float | None = None
    max_drawdown: float | None = None
    calmar: float | None = None
    # 评估
    category: BenchCategory | None = None
    # 时间窗口
    train_start: str | None = None
    train_end: str | None = None
    test_start: str | None = None
    test_end: str | None = None
    run_dir: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class DecaySnapshot:
    """某时点的衰减监控快照。"""

    id: int | None = None
    artifact_id: str = ""
    rolling_ic_mean: float | None = None
    rolling_ir: float | None = None
    baseline_ic_mean: float | None = None
    ic_ratio: float | None = None
    decay_signal: DecaySignal | None = None
    consecutive_warnings: int = 0
    detail: str | None = None
    created_at: str = ""


# ---------------------------------------------------------------------------
# 模型治理校验（纯函数：无 IO，不取当前时间）
# ---------------------------------------------------------------------------


def is_four_eyes_violation(artifact: Artifact) -> bool:
    """制品是否既由同一人开发、又由同一人批准（四眼原则违规）。

    四眼（maker-checker）原则要求开发与批准由不同人担任。本函数只**检测**，
    不抛异常、不阻断 —— 是否拒绝同一人开发/批准是机构政策决定，不是库的决定。

    Args:
        artifact: 待检查的制品记录。

    Returns:
        当 ``developer`` 与 ``approver`` 均已设置且指向同一人（大小写不敏感、
        去首尾空白比较）时为 True；任一为空或不同则为 False。
    """
    if not artifact.developer or not artifact.approver:
        return False
    return artifact.developer.strip().casefold() == artifact.approver.strip().casefold()


def validate_validation_status_transition(
    current: ValidationStatus, new: ValidationStatus
) -> None:
    """守护模型验证状态机。

    唯一硬规则：模型只有已经是 ``VALIDATED`` 才能置为 ``APPROVED``
    （对已 ``APPROVED`` 重复批准是无害的空操作）。其余迁移由调用方自行决定。

    Args:
        current: 变更前的验证状态。
        new: 请求的新验证状态。

    Raises:
        ValueError: 当 *new* 为 ``APPROVED`` 而 *current* 既非 ``VALIDATED``
            也非 ``APPROVED``。
    """
    if new is ValidationStatus.APPROVED and current not in (
        ValidationStatus.VALIDATED,
        ValidationStatus.APPROVED,
    ):
        raise ValueError(
            "cannot mark a model APPROVED from validation_status="
            f"{current.value!r}; it must reach VALIDATED first"
        )


def validate_model_registration(artifact: Artifact) -> None:
    """校验 *artifact* 携带了模型注册的最小字段集。

    没有声明用途、或没有声明局限的模型注册，在治理意义上并不构成注册 ——
    因此两者必填且不得为空白。

    Args:
        artifact: 待校验的制品/模型记录。

    Raises:
        ValueError: ``intended_use`` 或 ``limitations`` 缺失或仅含空白。
    """
    if not artifact.intended_use or not artifact.intended_use.strip():
        raise ValueError("intended_use is required and must be non-empty")
    if not artifact.limitations or not artifact.limitations.strip():
        raise ValueError("limitations is required and must be non-empty")


__all__ = [
    "BENCH_TYPES",
    "Artifact",
    "ArtifactStatus",
    "ArtifactType",
    "BenchCategory",
    "BenchResult",
    "DecaySignal",
    "DecaySnapshot",
    "ModelTier",
    "ValidationStatus",
    "is_four_eyes_violation",
    "validate_model_registration",
    "validate_validation_status_transition",
]

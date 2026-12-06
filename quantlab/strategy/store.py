"""策略/因子制品库的抽象协议 + 内存参考实现。

:class:`StrategyStoreProtocol` 定义持久化制品、回测结果与衰减快照的抽象接口；
:class:`InMemoryStrategyStore` 是 dict/list 支撑的完整参考实现，用于测试，也作为
具体后端（SQLite 等）的模板。生产落盘实现见 :mod:`quantlab.strategy.sqlite_store`。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/store.py @ 2026-12-06

from __future__ import annotations

import threading
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from functools import wraps
from typing import Callable, Protocol, Sequence, TypeVar, runtime_checkable

from quantlab.strategy.models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySnapshot,
    ValidationStatus,
    validate_validation_status_transition,
)

# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """返回当前 UTC 时间的 ISO-8601 字符串。"""
    return datetime.now(timezone.utc).isoformat()


def _new_artifact_id() -> str:
    """生成唯一制品 id。"""
    return f"art_{uuid.uuid4().hex[:12]}"


F = TypeVar("F", bound=Callable)


def _synchronized(method: F) -> F:
    """串行化对共享内存状态的访问。"""

    @wraps(method)
    def wrapper(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Protocol —— 抽象库接口
# ---------------------------------------------------------------------------


@runtime_checkable
class StrategyStoreProtocol(Protocol):
    """策略/因子制品库的抽象接口。

    具体实现可用 SQLite、DuckDB、JSON 或任何其他后端。
    """

    # --- 制品 CRUD ---

    def register_artifact(self, artifact: Artifact) -> str:
        """注册新制品，返回 artifact_id。"""
        ...

    def get_artifact(self, artifact_id: str) -> Artifact | None:
        """按 id 取单个制品，不存在返回 None。"""
        ...

    def list_artifacts(
        self,
        *,
        type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
        universe: str | None = None,
        limit: int = 100,
    ) -> Sequence[Artifact]:
        """带可选过滤的制品列表。"""
        ...

    def update_status(
        self,
        artifact_id: str,
        status: ArtifactStatus,
        *,
        reason: str | None = None,
    ) -> Artifact | None:
        """把制品迁移到新状态，返回更新后的制品或 None。"""
        ...

    def update_artifact(self, artifact: Artifact) -> Artifact | None:
        """整体替换制品记录，返回更新后的制品或 None。"""
        ...

    # --- 回测历史 ---

    def record_bench(self, result: BenchResult) -> int:
        """记录一条回测结果，返回结果 id。"""
        ...

    def record_bench_once(self, result: BenchResult) -> int | None:
        """原子地记录新证据；忽略位置与评级等元数据。"""
        ...

    def get_bench_history(
        self,
        artifact_id: str,
        *,
        limit: int = 50,
        bench_types: Sequence[str] | None = None,
    ) -> Sequence[BenchResult]:
        """取某制品的回测历史，最新在前。"""
        ...

    def has_bench_result(self, result: BenchResult) -> bool:
        """是否已存有完全相同的回测行。"""
        ...

    # --- 衰减快照 ---

    def record_decay_snapshot(self, snapshot: DecaySnapshot) -> int:
        """记录一条衰减监控快照，返回快照 id。"""
        ...

    def get_decay_history(
        self, artifact_id: str, *, limit: int = 20
    ) -> Sequence[DecaySnapshot]:
        """取某制品的衰减快照，最新在前。"""
        ...


# ---------------------------------------------------------------------------
# 内存参考实现
# ---------------------------------------------------------------------------


class InMemoryStrategyStore:
    """dict/list 支撑的 ``StrategyStoreProtocol`` 参考实现。

    通过 ``threading.RLock`` 保证线程安全。用于测试，也作为持久化后端模板。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._artifacts: dict[str, Artifact] = {}
        self._bench_results: list[BenchResult] = []
        self._decay_snapshots: list[DecaySnapshot] = []
        self._bench_counter: int = 0
        self._decay_counter: int = 0

    # -- 制品 CRUD -----------------------------------------------------------

    @_synchronized
    def register_artifact(self, artifact: Artifact) -> str:
        """注册新制品，分配 id 与时间戳。

        Returns:
            分配到的 ``artifact_id``。
        """
        for existing in self._artifacts.values():
            if existing.name == artifact.name and existing.universe == artifact.universe:
                raise ValueError(
                    f"artifact '{artifact.name}' already exists in "
                    f"universe '{artifact.universe}'"
                )
        # 全新记录没有既往验证历史，其隐含「当前」状态是 UNVALIDATED ——
        # 直接以 validation_status=APPROVED 注册会跳过 VALIDATED 这一步。
        validate_validation_status_transition(
            ValidationStatus.UNVALIDATED, artifact.validation_status
        )
        now = _now_iso()
        artifact_id = artifact.id or _new_artifact_id()
        stored = replace(
            artifact,
            id=artifact_id,
            created_at=artifact.created_at or now,
            updated_at=now,
        )
        self._artifacts[artifact_id] = stored
        return artifact_id

    @_synchronized
    def get_artifact(self, artifact_id: str) -> Artifact | None:
        """按 id 返回单个制品，或 ``None``。"""
        return self._artifacts.get(artifact_id)

    @_synchronized
    def list_artifacts(
        self,
        *,
        type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
        universe: str | None = None,
        limit: int = 100,
    ) -> Sequence[Artifact]:
        """带可组合过滤的制品列表，最新在前。"""
        results: list[tuple[int, Artifact]] = []
        for position, art in enumerate(self._artifacts.values()):
            if type is not None and art.type != type:
                continue
            if status is not None and art.status != status:
                continue
            if universe is not None and art.universe != universe:
                continue
            results.append((position, art))

        # 按 created_at 降序（最新在前），时间戳相同则按插入顺序打破平局。
        # 排序稳定、reverse=True 不重排相等键，因此没有 tiebreaker 时共享同一
        # 时间戳的记录会反过来以最旧在前返回。时间戳冲突很常见：_now_iso()
        # 的分辨率取决于系统时钟。
        results.sort(key=lambda pair: (pair[1].created_at or "", pair[0]), reverse=True)
        return [art for _, art in results[:limit]]

    @_synchronized
    def update_status(
        self,
        artifact_id: str,
        status: ArtifactStatus,
        *,
        reason: str | None = None,
    ) -> Artifact | None:
        """把制品迁移到新状态。

        迁移到 ``DISABLED`` 时设置 ``disabled_at`` / ``disabled_reason``。
        返回更新后的制品；id 不存在返回 ``None``。
        """
        existing = self._artifacts.get(artifact_id)
        if existing is None:
            return None

        now = _now_iso()
        updates: dict = {
            "status": status,
            "updated_at": now,
        }

        if status is ArtifactStatus.DISABLED:
            updates["disabled_at"] = now
            if reason is not None:
                updates["disabled_reason"] = reason
        else:
            # 离开 DISABLED 时清空禁用字段。
            if existing.status is ArtifactStatus.DISABLED:
                updates["disabled_at"] = None
                updates["disabled_reason"] = None

        updated = replace(existing, **updates)
        self._artifacts[artifact_id] = updated
        return updated

    @_synchronized
    def update_artifact(self, artifact: Artifact) -> Artifact | None:
        """整体替换制品记录。

        返回更新后的制品；id 不存在返回 ``None``。
        """
        existing = self._artifacts.get(artifact.id)
        if existing is None:
            return None

        # 验证状态机的结构性执行：未验证模型永远不能被直接改成 APPROVED。
        validate_validation_status_transition(
            existing.validation_status, artifact.validation_status
        )

        now = _now_iso()
        stored = replace(artifact, updated_at=now)
        self._artifacts[artifact.id] = stored
        return stored

    # -- 回测历史 ------------------------------------------------------------

    @_synchronized
    def record_bench(self, result: BenchResult) -> int:
        """记录一条回测结果，分配自增 id。

        Returns:
            分配到的结果 id。
        """
        self._bench_counter += 1
        now = _now_iso()
        stored = replace(
            result,
            id=self._bench_counter,
            created_at=result.created_at or now,
        )
        self._bench_results.append(stored)
        return stored.id

    @_synchronized
    def record_bench_once(self, result: BenchResult) -> int | None:
        """在与去重检查同一把锁内记录新证据。"""
        if self.has_bench_result(result):
            return None
        return self.record_bench(result)

    @_synchronized
    def get_bench_history(
        self,
        artifact_id: str,
        *,
        limit: int = 50,
        bench_types: Sequence[str] | None = None,
    ) -> Sequence[BenchResult]:
        """返回某制品的回测结果，最新在前。

        Args:
            artifact_id: 取哪个制品的回测行。
            limit: 最多返回多少行。
            bench_types: 给出时只返回这些 bench 类型的行，``limit`` 在过滤后生效。

        Returns:
            匹配的回测结果，最新在前。
        """
        matched = [
            r
            for r in self._bench_results
            if r.artifact_id == artifact_id
            and (bench_types is None or r.bench_type in bench_types)
        ]
        # id 随插入递增，可用来在时间戳相同时按「最新在前」打破平局。
        matched.sort(key=lambda r: (r.created_at or "", r.id or 0), reverse=True)
        return matched[:limit]

    @_synchronized
    def has_bench_result(self, result: BenchResult) -> bool:
        """返回是否已存有完全相同的回测行。

        Args:
            result: 候选度量；位置、时间与评级等元数据被忽略。

        Returns:
            已有同样制品、同样窗口与同样指标的行时为 ``True``。
        """
        probe = replace(
            result, id=None, created_at="", run_dir=None, bench_type="", category=None
        )
        return any(
            replace(
                stored, id=None, created_at="", run_dir=None, bench_type="", category=None
            )
            == probe
            for stored in self._bench_results
        )

    # -- 衰减快照 ------------------------------------------------------------

    @_synchronized
    def record_decay_snapshot(self, snapshot: DecaySnapshot) -> int:
        """记录一条衰减监控快照，分配自增 id。

        Returns:
            分配到的快照 id。
        """
        self._decay_counter += 1
        now = _now_iso()
        stored = replace(
            snapshot,
            id=self._decay_counter,
            created_at=snapshot.created_at or now,
        )
        self._decay_snapshots.append(stored)
        return stored.id

    @_synchronized
    def get_decay_history(
        self, artifact_id: str, *, limit: int = 20
    ) -> Sequence[DecaySnapshot]:
        """返回某制品的衰减快照，最新在前。"""
        matched = [s for s in self._decay_snapshots if s.artifact_id == artifact_id]
        # id 随插入递增，可用来在时间戳相同时按「最新在前」打破平局。
        matched.sort(key=lambda s: (s.created_at or "", s.id or 0), reverse=True)
        return matched[:limit]


__all__ = [
    "InMemoryStrategyStore",
    "StrategyStoreProtocol",
]

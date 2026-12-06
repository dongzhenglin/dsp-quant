"""SQLite 支撑的策略/因子制品库。

满足 :class:`quantlab.strategy.store.StrategyStoreProtocol`。使用 WAL 模式支持
并发读、外键约束保证引用完整性、``PRAGMA user_version`` 记录 schema 迁移版本。

存储位置（**非生产**）：默认 ``<quantlab_home>/strategy_store.db``，即
``<repo>/runtime/quantlab/strategy_store.db``（``%QUANTLAB_HOME%`` 可覆盖）。
绝不触碰 DSHQuant 的 ``data/``、``output/backtest_archive/`` 或任何既有数据库。
目录只在真正打开库时创建，import 期不产生任何文件。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/sqlite_store.py @ 2026-12-06
# 本地适配：默认库路径改由 _shared.strategy_store_db_path() 解析（替代
# src.config.accessor.get_env_config）；新增 close()/上下文管理器便于测试与
# Windows 下释放文件句柄；其余 SQL 与 schema 与上游一致（user_version=3）。

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Callable, Sequence, TypeVar

from quantlab.strategy._shared import strategy_store_db_path
from quantlab.strategy.models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchCategory,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
    ModelTier,
    ValidationStatus,
    validate_validation_status_transition,
)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# 模型治理迁移引入的 schema 版本（给 `artifacts` 增加 developer/owner/validator/
# approver/model_version/artifact_version/model_tier/intended_use/limitations/
# validation_status/validation_date 列）。改 PRAGMA user_version 只是记录意图；
# 迁移本身靠列存在性检查做到幂等，因此每次打开都能安全执行（覆盖被手工改过或
# 只迁移一半的库）。schema 版本 3 在 `artifacts` 上增加 ``derived_from``。
_SCHEMA_VERSION_ADAPTATION = 3
_ADAPTATION_COLUMNS: dict[str, str] = {
    "derived_from": "TEXT",
}

# column_name -> ALTER TABLE ADD COLUMN 用的 DDL 类型/默认值片段。
_GOVERNANCE_COLUMNS: dict[str, str] = {
    "developer": "TEXT",
    "owner": "TEXT",
    "validator": "TEXT",
    "approver": "TEXT",
    "model_version": "TEXT",
    "artifact_version": "TEXT",
    "model_tier": "TEXT",
    "intended_use": "TEXT",
    "limitations": "TEXT",
    "validation_status": "TEXT DEFAULT 'unvalidated'",
    "validation_date": "TEXT",
}

# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """返回当前 UTC 时间的 ISO-8601 字符串。"""
    return datetime.now(timezone.utc).isoformat()


def _new_artifact_id() -> str:
    """生成唯一制品 id。"""
    return f"art_{uuid.uuid4().hex[:12]}"


def _json_dumps(value: object) -> str:
    """把 *value* 序列化为紧凑 JSON 字符串。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_loads(value: str | None, default: object) -> object:
    """反序列化 JSON 字符串，空或损坏时返回 *default*。"""
    if not value:
        return default
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default


def _default_db_path() -> Path:
    """返回默认的策略库路径（``<quantlab_home>/strategy_store.db``）。

    解析发生在调用时而非 import 时：import 本模块不创建目录、不读环境变量。
    """
    return strategy_store_db_path()


F = TypeVar("F", bound=Callable)


def _synchronized(method: F) -> F:
    """串行化对共享 SQLite 连接的访问。"""

    @wraps(method)
    def wrapper(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# SqliteStrategyStore
# ---------------------------------------------------------------------------


class SqliteStrategyStore:
    """SQLite 支撑的策略/因子制品库。

    满足 :class:`~quantlab.strategy.store.StrategyStoreProtocol`。WAL 模式支持并发
    读，外键约束保证引用完整性，``PRAGMA user_version`` 记录 schema 版本。
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        """初始化策略库。

        Args:
            db_path: SQLite 数据库路径。省略时用
                ``<quantlab_home>/strategy_store.db``（``%QUANTLAB_HOME%`` 可覆盖
                ``quantlab_home()``）。父目录不存在时会被创建。
        """
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._lock = threading.RLock()
        self._init_db()

    # -- 生命周期 ------------------------------------------------------------

    def close(self) -> None:
        """关闭底层连接（本移植新增）。

        上游没有该方法；本移植加它是为了让测试与 ``TemporaryDirectory`` 在
        Windows 上能释放文件句柄 —— WAL 文件不关会拖住临时目录删除。
        重复调用安全。
        """
        conn = getattr(self, "_conn", None)
        if conn is None:
            return
        try:
            conn.close()
        finally:
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "SqliteStrategyStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- Schema 引导 ---------------------------------------------------------

    def _init_db(self) -> None:
        """按需建表并设置 PRAGMA。"""
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    id              TEXT PRIMARY KEY,
                    type            TEXT NOT NULL CHECK(type IN ('factor', 'strategy')),
                    name            TEXT NOT NULL,
                    source_paper    TEXT,
                    source_url      TEXT,
                    formula_latex   TEXT,
                    theme           TEXT,
                    columns_required TEXT,
                    decay_horizon   INTEGER DEFAULT 20,
                    signal_definition TEXT,
                    entry_rules     TEXT,
                    exit_rules      TEXT,
                    position_sizing TEXT,
                    universe        TEXT NOT NULL,
                    signal_engine_path TEXT,
                    run_dir         TEXT,
                    hypothesis_id   TEXT,
                    derived_from    TEXT,
                    status          TEXT NOT NULL DEFAULT 'created'
                                    CHECK(status IN (
                                        'created','benching','active',
                                        'monitoring','decayed','disabled')),
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    disabled_at     TEXT,
                    disabled_reason TEXT,
                    UNIQUE(name, universe)
                );

                CREATE TABLE IF NOT EXISTS bench_history (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    artifact_id     TEXT NOT NULL
                                    REFERENCES artifacts(id) ON DELETE CASCADE,
                    bench_type      TEXT NOT NULL
                                    CHECK(bench_type IN ('initial','periodic','manual')),
                    ic_mean         REAL,
                    ic_std          REAL,
                    ir              REAL,
                    ic_positive_ratio REAL,
                    t_stat          REAL,
                    sharpe          REAL,
                    annual_return   REAL,
                    max_drawdown    REAL,
                    calmar          REAL,
                    category        TEXT
                                    CHECK(category IN (
                                        'alive','reversed','dead',
                                        'confirmed_alive','noise')),
                    train_start     TEXT,
                    train_end       TEXT,
                    test_start      TEXT,
                    test_end        TEXT,
                    run_dir         TEXT,
                    created_at      TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS adaptation_bindings (
                    artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id) ON DELETE CASCADE,
                    contract TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS decay_snapshots (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    artifact_id     TEXT NOT NULL
                                    REFERENCES artifacts(id) ON DELETE CASCADE,
                    rolling_ic_mean     REAL,
                    rolling_ir          REAL,
                    baseline_ic_mean    REAL,
                    ic_ratio            REAL,
                    decay_signal    TEXT
                                    CHECK(decay_signal IN (
                                        'healthy','warning','decayed','critical')),
                    consecutive_warnings INTEGER DEFAULT 0,
                    detail          TEXT,
                    created_at      TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_artifacts_status
                    ON artifacts(status);
                CREATE INDEX IF NOT EXISTS idx_artifacts_type
                    ON artifacts(type);
                CREATE INDEX IF NOT EXISTS idx_bench_artifact
                    ON bench_history(artifact_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_decay_artifact
                    ON decay_snapshots(artifact_id, created_at);
                """
            )
            if self._conn.execute("PRAGMA user_version").fetchone()[0] < 1:
                self._conn.execute("PRAGMA user_version=1")
            self._migrate_artifact_columns()
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version < _SCHEMA_VERSION_ADAPTATION:
                self._conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION_ADAPTATION}")
            self._conn.commit()

    def _migrate_artifact_columns(self) -> None:
        """补齐 ``artifacts`` 的可选列。

        幂等：每次 ``ALTER TABLE ADD COLUMN`` 前先查 ``PRAGMA table_info``。
        """
        existing_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(artifacts)")
        }
        extra = {**_GOVERNANCE_COLUMNS, **_ADAPTATION_COLUMNS}
        for column, ddl in extra.items():
            if column not in existing_columns:
                self._conn.execute(f"ALTER TABLE artifacts ADD COLUMN {column} {ddl}")

    # -- 写事务 --------------------------------------------------------------

    @contextmanager
    def _write_transaction(self):
        """开启 IMMEDIATE 写事务，保证跨连接安全。"""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    # -- 行转换 --------------------------------------------------------------

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> Artifact:
        """把数据库行转成 ``Artifact``。"""
        return Artifact(
            id=row["id"],
            type=ArtifactType(row["type"]),
            name=row["name"],
            universe=row["universe"],
            source_paper=row["source_paper"],
            source_url=row["source_url"],
            formula_latex=row["formula_latex"],
            theme=tuple(_json_loads(row["theme"], [])),
            columns_required=tuple(_json_loads(row["columns_required"], [])),
            decay_horizon=row["decay_horizon"],
            signal_definition=row["signal_definition"],
            entry_rules=row["entry_rules"],
            exit_rules=row["exit_rules"],
            position_sizing=row["position_sizing"],
            signal_engine_path=row["signal_engine_path"],
            run_dir=row["run_dir"],
            hypothesis_id=row["hypothesis_id"],
            derived_from=row["derived_from"],
            status=ArtifactStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            disabled_at=row["disabled_at"],
            disabled_reason=row["disabled_reason"],
            developer=row["developer"],
            owner=row["owner"],
            validator=row["validator"],
            approver=row["approver"],
            model_version=row["model_version"],
            artifact_version=row["artifact_version"],
            model_tier=ModelTier(row["model_tier"]) if row["model_tier"] else None,
            intended_use=row["intended_use"],
            limitations=row["limitations"],
            validation_status=(
                ValidationStatus(row["validation_status"])
                if row["validation_status"]
                else ValidationStatus.UNVALIDATED
            ),
            validation_date=row["validation_date"],
        )

    @staticmethod
    def _row_to_bench_result(row: sqlite3.Row) -> BenchResult:
        """把数据库行转成 ``BenchResult``。"""
        category = row["category"]
        return BenchResult(
            id=row["id"],
            artifact_id=row["artifact_id"],
            bench_type=row["bench_type"],
            ic_mean=row["ic_mean"],
            ic_std=row["ic_std"],
            ir=row["ir"],
            ic_positive_ratio=row["ic_positive_ratio"],
            t_stat=row["t_stat"],
            sharpe=row["sharpe"],
            annual_return=row["annual_return"],
            max_drawdown=row["max_drawdown"],
            calmar=row["calmar"],
            category=BenchCategory(category) if category else None,
            train_start=row["train_start"],
            train_end=row["train_end"],
            test_start=row["test_start"],
            test_end=row["test_end"],
            run_dir=row["run_dir"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_decay_snapshot(row: sqlite3.Row) -> DecaySnapshot:
        """把数据库行转成 ``DecaySnapshot``。"""
        signal = row["decay_signal"]
        return DecaySnapshot(
            id=row["id"],
            artifact_id=row["artifact_id"],
            rolling_ic_mean=row["rolling_ic_mean"],
            rolling_ir=row["rolling_ir"],
            baseline_ic_mean=row["baseline_ic_mean"],
            ic_ratio=row["ic_ratio"],
            decay_signal=DecaySignal(signal) if signal else None,
            consecutive_warnings=row["consecutive_warnings"],
            detail=row["detail"],
            created_at=row["created_at"],
        )

    # -- 制品 CRUD -----------------------------------------------------------

    @_synchronized
    def register_artifact(
        self, artifact: Artifact, *, adaptation_binding: dict | None = None
    ) -> str:
        """注册新制品，返回 artifact_id。"""
        # 全新记录没有既往验证历史，其隐含「当前」状态是 UNVALIDATED ——
        # 直接以 validation_status=APPROVED 注册会跳过 VALIDATED 这一步。
        validate_validation_status_transition(
            ValidationStatus.UNVALIDATED, artifact.validation_status
        )

        now = _now_iso()
        artifact_id = artifact.id or _new_artifact_id()
        created_at = artifact.created_at or now

        try:
            with self._write_transaction():
                self._conn.execute(
                    """
                    INSERT INTO artifacts (
                        id, type, name, source_paper, source_url, formula_latex,
                        theme, columns_required, decay_horizon, signal_definition,
                        entry_rules, exit_rules, position_sizing, universe,
                        signal_engine_path, run_dir, hypothesis_id, derived_from, status,
                        created_at, updated_at, disabled_at, disabled_reason,
                        developer, owner, validator, approver, model_version,
                        artifact_version, model_tier, intended_use, limitations,
                        validation_status, validation_date
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact_id,
                        artifact.type.value,
                        artifact.name,
                        artifact.source_paper,
                        artifact.source_url,
                        artifact.formula_latex,
                        _json_dumps(list(artifact.theme)),
                        _json_dumps(list(artifact.columns_required)),
                        artifact.decay_horizon,
                        artifact.signal_definition,
                        artifact.entry_rules,
                        artifact.exit_rules,
                        artifact.position_sizing,
                        artifact.universe,
                        artifact.signal_engine_path,
                        artifact.run_dir,
                        artifact.hypothesis_id,
                        artifact.derived_from,
                        artifact.status.value,
                        created_at,
                        now,
                        artifact.disabled_at,
                        artifact.disabled_reason,
                        artifact.developer,
                        artifact.owner,
                        artifact.validator,
                        artifact.approver,
                        artifact.model_version,
                        artifact.artifact_version,
                        artifact.model_tier.value if artifact.model_tier else None,
                        artifact.intended_use,
                        artifact.limitations,
                        artifact.validation_status.value,
                        artifact.validation_date,
                    ),
                )
                if adaptation_binding is not None:
                    self._conn.execute(
                        "INSERT INTO adaptation_bindings VALUES (?, ?)",
                        (artifact_id, _json_dumps(adaptation_binding)),
                    )
        except sqlite3.IntegrityError as exc:
            if "artifacts.name" in str(exc):
                raise ValueError(
                    f"artifact '{artifact.name}' already exists in "
                    f"universe '{artifact.universe}'"
                ) from exc
            raise
        return artifact_id

    @_synchronized
    def get_artifact(self, artifact_id: str) -> Artifact | None:
        """按 id 取单个制品，不存在返回 ``None``。"""
        row = self._conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)
        ).fetchone()
        return self._row_to_artifact(row) if row else None

    @_synchronized
    def get_adaptation_binding(self, artifact_id: str) -> dict | None:
        """返回已准备适配的不可变输入契约（供 ``adaptation`` 模块使用）。"""
        row = self._conn.execute(
            "SELECT contract FROM adaptation_bindings WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        return json.loads(row["contract"]) if row else None

    @_synchronized
    def list_artifacts(
        self,
        *,
        type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
        universe: str | None = None,
        limit: int = 100,
    ) -> Sequence[Artifact]:
        """带可选过滤的制品列表，最新在前。"""
        clauses: list[str] = []
        params: list[object] = []

        if type is not None:
            clauses.append("type = ?")
            params.append(type.value)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if universe is not None:
            clauses.append("universe = ?")
            params.append(universe)

        where = ""
        if clauses:
            where = "WHERE " + " AND ".join(clauses)

        rows = self._conn.execute(
            f"SELECT * FROM artifacts {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [self._row_to_artifact(row) for row in rows]

    @_synchronized
    def update_status(
        self,
        artifact_id: str,
        status: ArtifactStatus,
        *,
        reason: str | None = None,
    ) -> Artifact | None:
        """把制品迁移到新状态。

        迁移到 ``DISABLED`` 时设置 ``disabled_at``，离开时清空。
        返回更新后的制品；id 不存在返回 ``None``。
        """
        with self._write_transaction():
            existing = self.get_artifact(artifact_id)
            if existing is None:
                return None

            now = _now_iso()
            if status is ArtifactStatus.DISABLED:
                disabled_at = now
                disabled_reason = (
                    reason if reason is not None else existing.disabled_reason
                )
            elif existing.status is ArtifactStatus.DISABLED:
                disabled_at = None
                disabled_reason = None
            else:
                disabled_at = existing.disabled_at
                disabled_reason = existing.disabled_reason

            self._conn.execute(
                """
                UPDATE artifacts
                SET status = ?, updated_at = ?, disabled_at = ?, disabled_reason = ?
                WHERE id = ?
                """,
                (status.value, now, disabled_at, disabled_reason, artifact_id),
            )
            return self.get_artifact(artifact_id)

    @_synchronized
    def update_artifact(self, artifact: Artifact) -> Artifact | None:
        """整体替换制品记录，返回更新后的制品或 ``None``。"""
        with self._write_transaction():
            existing = self.get_artifact(artifact.id)
            if existing is None:
                return None

            validate_validation_status_transition(
                existing.validation_status, artifact.validation_status
            )
            now = _now_iso()
            self._conn.execute(
                """
                UPDATE artifacts
                SET type = ?, name = ?, source_paper = ?, source_url = ?,
                    formula_latex = ?, theme = ?, columns_required = ?,
                    decay_horizon = ?, signal_definition = ?,
                    entry_rules = ?, exit_rules = ?, position_sizing = ?,
                    universe = ?, signal_engine_path = ?, run_dir = ?,
                    hypothesis_id = ?, derived_from = ?, status = ?, updated_at = ?,
                    disabled_at = ?, disabled_reason = ?,
                    developer = ?, owner = ?, validator = ?, approver = ?,
                    model_version = ?, artifact_version = ?, model_tier = ?,
                    intended_use = ?, limitations = ?, validation_status = ?,
                    validation_date = ?
                WHERE id = ?
                """,
                (
                    artifact.type.value,
                    artifact.name,
                    artifact.source_paper,
                    artifact.source_url,
                    artifact.formula_latex,
                    _json_dumps(list(artifact.theme)),
                    _json_dumps(list(artifact.columns_required)),
                    artifact.decay_horizon,
                    artifact.signal_definition,
                    artifact.entry_rules,
                    artifact.exit_rules,
                    artifact.position_sizing,
                    artifact.universe,
                    artifact.signal_engine_path,
                    artifact.run_dir,
                    artifact.hypothesis_id,
                    artifact.derived_from,
                    artifact.status.value,
                    now,
                    artifact.disabled_at,
                    artifact.disabled_reason,
                    artifact.developer,
                    artifact.owner,
                    artifact.validator,
                    artifact.approver,
                    artifact.model_version,
                    artifact.artifact_version,
                    artifact.model_tier.value if artifact.model_tier else None,
                    artifact.intended_use,
                    artifact.limitations,
                    artifact.validation_status.value,
                    artifact.validation_date,
                    artifact.id,
                ),
            )
            return self.get_artifact(artifact.id)

    # -- 回测历史 ------------------------------------------------------------

    @staticmethod
    def _bench_values(result: BenchResult) -> dict[str, object]:
        """一条回测行除 ``id`` / ``created_at`` 之外的列值。

        同一份字典同时服务插入与去重检查，这样给一边加列不会漏掉另一边。
        """
        return {
            "artifact_id": result.artifact_id,
            "bench_type": result.bench_type,
            "ic_mean": result.ic_mean,
            "ic_std": result.ic_std,
            "ir": result.ir,
            "ic_positive_ratio": result.ic_positive_ratio,
            "t_stat": result.t_stat,
            "sharpe": result.sharpe,
            "annual_return": result.annual_return,
            "max_drawdown": result.max_drawdown,
            "calmar": result.calmar,
            "category": result.category.value if result.category else None,
            "train_start": result.train_start,
            "train_end": result.train_end,
            "test_start": result.test_start,
            "test_end": result.test_end,
            "run_dir": result.run_dir,
        }

    @_synchronized
    def record_bench(self, result: BenchResult) -> int:
        """记录一条回测结果，返回结果 id。"""
        with self._write_transaction():
            return self._insert_bench(result)

    def _insert_bench(self, result: BenchResult) -> int:
        """在调用方的事务内插入。"""
        values = self._bench_values(result)
        values["created_at"] = result.created_at or _now_iso()
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)

        cursor = self._conn.execute(
            f"INSERT INTO bench_history ({columns}) VALUES ({placeholders})",
            list(values.values()),
        )
        return cursor.lastrowid  # type: ignore[return-value]

    @_synchronized
    def record_bench_once(self, result: BenchResult) -> int | None:
        """原子地记录一次度量，重复时返回 None。

        ``BEGIN IMMEDIATE`` 把检查与插入跨连接串行化。目录、时间戳、bench 标签
        与评级都不构成证据差异。
        """
        with self._write_transaction():
            if self.has_bench_result(result):
                return None
            return self._insert_bench(result)

    @_synchronized
    def get_bench_history(
        self,
        artifact_id: str,
        *,
        limit: int = 50,
        bench_types: Sequence[str] | None = None,
    ) -> Sequence[BenchResult]:
        """取某制品的回测历史，最新在前。

        Args:
            artifact_id: 取哪个制品的回测行。
            limit: 最多返回多少行。
            bench_types: 给出时只返回这些 bench 类型的行，``limit`` 在过滤后生效。

        Returns:
            匹配的回测结果，最新在前。
        """
        type_clause = ""
        params: list[object] = [artifact_id]
        if bench_types is not None:
            types = list(bench_types)
            if not types:
                return []
            type_clause = f"AND bench_type IN ({', '.join('?' for _ in types)})"
            params.extend(types)
        params.append(limit)
        rows = self._conn.execute(
            f"""
            SELECT * FROM bench_history
            WHERE artifact_id = ? {type_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [self._row_to_bench_result(row) for row in rows]

    @_synchronized
    def has_bench_result(self, result: BenchResult) -> bool:
        """返回是否已存有完全相同的回测行。

        用 ``IS`` 而不是 ``=``，使两个缺失值也相等 —— 两边都缺的指标仍算匹配。

        Args:
            result: 候选度量；位置、时间与评级等元数据被忽略。

        Returns:
            已有同样制品、同样窗口与同样指标的行时为 ``True``。
        """
        values = self._bench_values(result)
        for metadata in ("run_dir", "bench_type", "category"):
            values.pop(metadata)
        where = " AND ".join(f"{column} IS ?" for column in values)
        row = self._conn.execute(
            f"SELECT 1 FROM bench_history WHERE {where} LIMIT 1",
            list(values.values()),
        ).fetchone()
        return row is not None

    # -- 衰减快照 ------------------------------------------------------------

    @_synchronized
    def record_decay_snapshot(self, snapshot: DecaySnapshot) -> int:
        """记录一条衰减监控快照，返回快照 id。"""
        now = _now_iso()
        created_at = snapshot.created_at or now
        signal_value = snapshot.decay_signal.value if snapshot.decay_signal else None

        with self._write_transaction():
            cursor = self._conn.execute(
                """
                INSERT INTO decay_snapshots (
                    artifact_id, rolling_ic_mean, rolling_ir,
                    baseline_ic_mean, ic_ratio, decay_signal,
                    consecutive_warnings, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.artifact_id,
                    snapshot.rolling_ic_mean,
                    snapshot.rolling_ir,
                    snapshot.baseline_ic_mean,
                    snapshot.ic_ratio,
                    signal_value,
                    snapshot.consecutive_warnings,
                    snapshot.detail,
                    created_at,
                ),
            )
            return cursor.lastrowid  # type: ignore[return-value]

    @_synchronized
    def get_decay_history(
        self, artifact_id: str, *, limit: int = 20
    ) -> Sequence[DecaySnapshot]:
        """取某制品的衰减快照，最新在前。"""
        rows = self._conn.execute(
            """
            SELECT * FROM decay_snapshots
            WHERE artifact_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (artifact_id, limit),
        ).fetchall()
        return [self._row_to_decay_snapshot(row) for row in rows]


__all__ = ["SqliteStrategyStore"]

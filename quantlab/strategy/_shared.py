"""策略层共享路径解析与进程级 store 单例。

上游 ``strategy_store/_shared.py`` 只持有一个 ``SqliteStrategyStore`` 单例，数据库
路径由 ``src.config.accessor.get_env_config`` / ``src.config.paths.get_runtime_root``
提供。本移植把这两处配置依赖替换为下面的**本地解析器**：

* :func:`repo_root` —— 从本文件向上走，找含 ``AGENTS.md`` 的目录；
  找不到则回退 ``Path(__file__).resolve().parents[2]``。
* :func:`quantlab_home` —— ``%QUANTLAB_HOME%`` 优先，否则 ``<repo>/runtime/quantlab``。

硬约束（见 ``quantlab/PORTING.md`` 第 3 条）：**import 期绝不创建目录**。所有
``mkdir`` 只发生在真正打开数据库时（``SqliteStrategyStore.__init__`` /
``EvidenceStore.__init__``），且只发生在 :func:`quantlab_home` 之下。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/_shared.py @ 2026-12-06
# 本地适配：路径解析内置（替代 src.config.accessor / src.config.paths），
# get_store() 改为惰性 import 以断开 _shared ↔ sqlite_store 的循环依赖。

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查，运行期不导入
    from quantlab.strategy.sqlite_store import SqliteStrategyStore

#: 覆盖 quantlab 运行根目录的环境变量名。
HOME_ENV_VAR = "QUANTLAB_HOME"

#: 仓库根目录的判定标记（与 PORTING.md 同源）。
REPO_MARKER = "AGENTS.md"

#: 运行期默认根目录（相对仓库根）。
DEFAULT_HOME_PARTS = ("runtime", "quantlab")

#: 策略库默认文件名。
STRATEGY_STORE_DB_FILENAME = "strategy_store.db"

#: 证据库默认文件名（上游为 ``strategy_discovery.db``，此处随之重命名）。
EVIDENCE_DB_FILENAME = "strategy_evidence.db"

_store: "SqliteStrategyStore | None" = None


def repo_root() -> Path:
    """返回 DSHQuant 仓库根目录。

    从本文件所在目录逐级向上查找含 ``AGENTS.md`` 的目录；找不到时回退
    ``Path(__file__).resolve().parents[2]``（即 ``quantlab/strategy/x.py`` → 仓库根）。
    纯路径探测，不创建任何东西。
    """
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / REPO_MARKER).is_file():
            return candidate
    return here.parents[2]


def quantlab_home() -> Path:
    """返回 quantlab 运行根目录。

    ``%QUANTLAB_HOME%`` 已设置则用它（展开 ``~``），否则用
    ``<repo_root>/runtime/quantlab``。本函数**不创建目录**，也不读数据库。
    """
    raw = os.environ.get(HOME_ENV_VAR, "").strip()
    if raw:
        return Path(raw).expanduser()
    return repo_root().joinpath(*DEFAULT_HOME_PARTS)


def strategy_store_db_path() -> Path:
    """策略库默认落盘路径：``<quantlab_home>/strategy_store.db``。

    非生产位置：绝不指向 DSHQuant 的 ``data/``、``output/backtest_archive/``
    或任何既有数据库。
    """
    return quantlab_home() / STRATEGY_STORE_DB_FILENAME


def evidence_db_path() -> Path:
    """证据库默认落盘路径：``<quantlab_home>/strategy_evidence.db``。"""
    return quantlab_home() / EVIDENCE_DB_FILENAME


def get_store() -> "SqliteStrategyStore":
    """返回进程级策略库单例（首次调用时才建库/建目录）。

    ``SqliteStrategyStore`` 在此惰性导入：``sqlite_store`` 顶层需要本模块的
    路径解析器，若本模块再在顶层导入它，import 顺序会成环。
    """
    global _store
    if _store is None:
        from quantlab.strategy.sqlite_store import SqliteStrategyStore

        _store = SqliteStrategyStore()
    return _store


def reset_store() -> None:
    """丢弃进程级单例（测试/切换 ``QUANTLAB_HOME`` 后调用）。"""
    global _store
    if _store is not None:
        try:
            _store.close()
        except Exception:  # noqa: BLE001 — 清理路径不因连接异常而失败
            pass
    _store = None


__all__ = [
    "DEFAULT_HOME_PARTS",
    "EVIDENCE_DB_FILENAME",
    "HOME_ENV_VAR",
    "REPO_MARKER",
    "STRATEGY_STORE_DB_FILENAME",
    "evidence_db_path",
    "get_store",
    "quantlab_home",
    "repo_root",
    "reset_store",
    "strategy_store_db_path",
]

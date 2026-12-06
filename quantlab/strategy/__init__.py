# -*- coding: utf-8 -*-
"""quantlab.strategy —— 策略库、衰减监控、反过拟合守卫与证据存储。

移植自 HKUDS/Vibe-Trading（MIT，快照 2026-12-06）的 ``agent/src/strategy_store/``
与 ``agent/src/strategy_discovery/``。契约见 ``quantlab/PORTING.md``（规则 1-9）。

子模块
------
``models``        策略/因子制品记录（Artifact / BenchResult / DecaySnapshot）、
                  生命周期枚举、模型治理校验（四眼原则、验证状态机）
``metrics``       基线 vs 近期衰减指标（IC / Sharpe），衰减视野 ``horizon`` 可调
``decay``         衰减状态机：判定 healthy/warning/decayed/critical 并推出状态迁移；
                  ``evaluate_strategy_decay`` 是一站式入口（本层头号特性）
``store``         抽象协议 ``StrategyStoreProtocol`` + 内存参考实现
``sqlite_store``  SQLite 落盘实现（WAL、外键、PRAGMA user_version 迁移）
``evidence``      逐 regime 策略证据：模型 + 阈值 + SQLite 库 + 证据闸门
``run_artifacts`` 回测 run 产物的只读解析（trades.csv / equity.csv / state.json）
``guard``         反过拟合与泄漏守卫（前视列、指标自洽、Sharpe×换手不可能性、
                  切分泄漏、CSCV PBO）+ 上游原样的工具注册路由守卫
``_shared``       路径解析器（``quantlab_home()``）与进程级 store 单例
``selftest``      ``run() -> dict``：合成数据断言，失败不抛异常

存储位置（**非生产**）
----------------------
默认 ``<repo>/runtime/quantlab/strategy_store.db`` 与
``<repo>/runtime/quantlab/strategy_evidence.db``；``%QUANTLAB_HOME%`` 可覆盖根目录。
本层**绝不**写入 DSHQuant 的 ``data/``、``output/backtest_archive/`` 或任何既有
数据库，也不在 import 期创建目录。

**未移植**（及原因）
--------------------
- ``strategy_store/adaptation.py``、``strategy_discovery/adaptation.py``、
  ``adaptation_workflow.py``：依赖上游 backtest runner 的运行配置与 registry 内部
  结构（``load_strategy_generate`` 一类的 prompt/工具装载），DSHQuant 没有对应
  物；强行移植会把未验证的编排层带进来。策略本体的注册/评测/衰减链路已完整。
- ``strategy_discovery/evidence_harness.py``：在回测产物上重算证据行，绑定上游
  ``backtest`` 引擎的 run 目录布局与 metrics schema；DSHQuant 的回测主引擎是
  ``backtest/bt_runner``，桥接应由 ``quantlab/adapters`` 提供，不在本层硬编码。
- ``strategy_discovery/facade.py``：tool 层门面（``list_strategies`` /
  ``query_strategies`` 等）依赖 agent 工具注册表与 prompt 装配。其证据闸门逻辑
  已降为纯函数 ``evidence.evidence_verdict``，可在 deck/API 层直接复用。
- ``strategy_store/__init__.py`` 的 ``__all__`` 已并入本文件导出。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/__init__.py
#                                     + agent/src/strategy_discovery/__init__.py @ 2026-12-06

from __future__ import annotations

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
)

__version__ = "0.1.0"

#: 本层子模块清单（供 deck/API 枚举）。
SUBMODULES = (
    "models",
    "metrics",
    "decay",
    "store",
    "sqlite_store",
    "evidence",
    "run_artifacts",
    "guard",
    "_shared",
    "selftest",
)

#: 未移植的上游模块及原因。
OMITTED = {
    "strategy_store/adaptation.py": "依赖上游 backtest runner 配置，DSHQuant 无对应物",
    "strategy_discovery/adaptation.py": "同上（策略派生编排层）",
    "strategy_discovery/adaptation_workflow.py": "同上（多步工作流编排）",
    "strategy_discovery/evidence_harness.py": "绑定上游回测 run 布局，桥接归 quantlab/adapters",
    "strategy_discovery/facade.py": "agent 工具层门面；证据闸门已降为 evidence_verdict",
}

PROVENANCE = {
    "upstream": "https://github.com/HKUDS/Vibe-Trading",
    "license": "MIT",
    "snapshot": "2026-12-06",
    "sources": (
        "agent/src/strategy_store/models.py",
        "agent/src/strategy_store/metrics.py",
        "agent/src/strategy_store/decay.py",
        "agent/src/strategy_store/store.py",
        "agent/src/strategy_store/sqlite_store.py",
        "agent/src/strategy_store/_shared.py",
        "agent/src/strategy_discovery/models.py",
        "agent/src/strategy_discovery/evidence_store.py",
        "agent/src/strategy_discovery/run_artifacts.py",
        "agent/src/strategy_discovery/guard.py",
    ),
}

__all__ = [
    "Artifact",
    "ArtifactStatus",
    "ArtifactType",
    "BenchCategory",
    "BenchResult",
    "DecaySignal",
    "DecaySnapshot",
    "ModelTier",
    "OMITTED",
    "PROVENANCE",
    "SUBMODULES",
    "ValidationStatus",
    "__version__",
]

# -*- coding: utf-8 -*-
"""
execution — DSHQuant 执行层（订单生命周期 / 派单 / 止损执行 / 券商适配）

分层定位：
    选股(ranking/pool) → 风控(risk) → **执行层(本包)** → 券商(adapter)

本包只负责"把已决定的下单意图可靠送到券商并跟踪到终态"，不产生交易信号。

快速上手（模拟盘）：
    from execution import (load_execution_config, load_risk_config, ExecutionStore,
                           PaperBroker, DispatchQueue, PlanExecutor, StopDaemon,
                           TradePlan, PlanOrder, PriceType)

    cfg    = load_execution_config()
    store  = ExecutionStore()
    dq     = DispatchQueue(cfg, order_handler=None)
    broker = PaperBroker(cfg, store=store)
    ex     = PlanExecutor(cfg, store, broker, dispatch=dq)
    dq.set_order_handler(ex.handle_order)      # 解耦构造顺序
    dq.set_cancel_handler(ex.handle_cancel)
    dq.start()

    ex.execute_plan(TradePlan(plan_id="2026-09-16-A", orders=[
        PlanOrder(code="600519.SH", side="buy", qty=200, price_type=PriceType.MARKET.value)]))
    dq.stop()

模块清单：
    codes.py           代码口径收敛（分层声明，禁止手写切片）
    types.py           基础类型与状态枚举
    order_state.py     订单状态机（含撤单重试边）
    config.py          配置加载（config/execution.yaml，缺失不崩溃）
    broker_base.py     券商适配器接口
    paper_broker.py    模拟盘适配器（含 bars.db 行情源与陈旧度检测）
    store.py           SQLite 持久化（订单/计划幂等/事件/告警/止损）
    dispatch_queue.py  双通道派单（下单串行节流、撤单独立通道）
    stop_daemon.py     止损执行守护（失败重试+告警，不静默失效）
    plan_executor.py   计划执行（持久化幂等、先卖后买、超时撤单、对账）
    selftest.py        端到端自测（可执行）
"""
from .broker_base import BrokerAdapter, BrokerError, BrokerNotReady, CancelResult, Position
from .codes import CodeFormatError
from .config import (ExecutionConfig, load_execution_config, load_risk_config)
from .dispatch_queue import DispatchLane, DispatchQueue
from .order_state import IllegalTransition, OrderStateMachine
from .paper_broker import BarsPriceProvider, DictPriceProvider, PaperBroker
from .plan_executor import PlanExecutor, new_client_order_id
from .stop_daemon import StopDaemon
from .store import ExecutionStore
from .order_types import (BrokerOrder, OPEN_STATES, OrderRequest, OrderSide, OrderStatus,
                          PlanOrder, PriceType, TERMINAL_STATES, TradePlan)

__all__ = [
    # 类型
    "OrderRequest", "BrokerOrder", "PlanOrder", "TradePlan",
    "OrderSide", "OrderStatus", "PriceType", "TERMINAL_STATES", "OPEN_STATES",
    # 状态机
    "OrderStateMachine", "IllegalTransition",
    # 配置
    "ExecutionConfig", "load_execution_config", "load_risk_config",
    # 持久化
    "ExecutionStore",
    # 券商
    "BrokerAdapter", "BrokerError", "BrokerNotReady", "CancelResult", "Position",
    "PaperBroker", "BarsPriceProvider", "DictPriceProvider",
    # 派单
    "DispatchQueue", "DispatchLane",
    # 执行
    "PlanExecutor", "StopDaemon", "new_client_order_id",
    # 代码口径
    "CodeFormatError",
]

__version__ = "0.1.0"

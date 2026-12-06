# -*- coding: utf-8 -*-
"""
execution/order_state.py — 订单状态机

为什么要状态机：实盘最贵的 bug 不是"下错单"，而是"状态判断错"——
把「报撤中」当成「已撤」会重复下单，把「部成」当成「已成」会漏掉剩余仓位。
把允许的迁移显式写死，非法迁移立刻报错，比散落各处的 if 判断可靠得多。

设计要点：
- 允许迁移表是唯一事实来源，新增状态必须在此登记
- CANCEL_FAILED -> CANCELLING 这条重试边是刻意保留的：
  撤单失败不代表委托已终结，必须能再次发起撤单
- 与券商无关；纯内存、无 I/O，便于单测
"""
from typing import Dict, Optional, Set

from .order_types import OrderStatus, TERMINAL_STATES, OPEN_STATES

#: 允许的状态迁移：{当前状态: {可达状态}}
ALLOWED_TRANSITIONS: Dict[OrderStatus, Set[OrderStatus]] = {
    OrderStatus.PENDING: {
        OrderStatus.SUBMITTED, OrderStatus.PARTIAL_FILL,
        OrderStatus.FILLED, OrderStatus.REJECTED, OrderStatus.EXPIRED,
    },
    OrderStatus.SUBMITTED: {
        OrderStatus.PARTIAL_FILL, OrderStatus.FILLED,
        OrderStatus.CANCELLING, OrderStatus.REJECTED, OrderStatus.EXPIRED,
    },
    OrderStatus.PARTIAL_FILL: {
        OrderStatus.FILLED, OrderStatus.CANCELLING,
        OrderStatus.PARTIAL_CANCELLED, OrderStatus.REJECTED,
    },
    OrderStatus.CANCELLING: {
        OrderStatus.CANCELLED, OrderStatus.PARTIAL_CANCELLED,
        OrderStatus.CANCEL_FAILED, OrderStatus.FILLED,
    },
    OrderStatus.CANCEL_FAILED: {
        OrderStatus.CANCELLING,      # ← 重试撤单（关键边）
        OrderStatus.FILLED,          # 撤单失败期间可能已成交
        OrderStatus.EXPIRED,
    },
    # 以下为终态，不允许再迁移
    OrderStatus.FILLED: set(),
    OrderStatus.CANCELLED: set(),
    OrderStatus.PARTIAL_CANCELLED: set(),
    OrderStatus.REJECTED: set(),
    OrderStatus.EXPIRED: set(),
}


class IllegalTransition(ValueError):
    """非法状态迁移。"""


class OrderStateMachine:
    """内存态订单状态机。同一实例可管理多笔订单（按 client_order_id 索引）。"""

    def __init__(self) -> None:
        self._states: Dict[str, OrderStatus] = {}

    # ---------- 查询 ----------
    def current(self, client_order_id: str) -> OrderStatus:
        """未登记的订单视为 PENDING（尚未提交）。"""
        return self._states.get(client_order_id, OrderStatus.PENDING)

    def is_terminal(self, client_order_id: str) -> bool:
        return self.current(client_order_id) in TERMINAL_STATES

    def is_open(self, client_order_id: str) -> bool:
        return self.current(client_order_id) in OPEN_STATES

    def known(self, client_order_id: str) -> bool:
        return client_order_id in self._states

    # ---------- 变更 ----------
    def can_transition(self, client_order_id: str, new_state: OrderStatus) -> bool:
        old = self.current(client_order_id)
        if old == new_state:
            return True
        return new_state in ALLOWED_TRANSITIONS.get(old, set())

    def transition(self, client_order_id: str, new_state: OrderStatus) -> bool:
        """按允许迁移表迁移；非法迁移抛 IllegalTransition。

        幂等：迁移到当前状态视为成功（券商会重复推送同一状态）。
        """
        if not isinstance(new_state, OrderStatus):
            new_state = OrderStatus(new_state)
        old = self.current(client_order_id)
        if old == new_state:
            return True
        if new_state not in ALLOWED_TRANSITIONS.get(old, set()):
            raise IllegalTransition(
                "非法状态迁移: %s -> %s (client_order_id=%s)"
                % (old.value, new_state.value, client_order_id)
            )
        self._states[client_order_id] = new_state
        return True

    def restore(self, client_order_id: str, state: OrderStatus) -> None:
        """从持久化恢复时直接置位（绕过迁移校验）。仅限加载使用。"""
        if not isinstance(state, OrderStatus):
            state = OrderStatus(state)
        self._states[client_order_id] = state

    def snapshot(self) -> Dict[str, str]:
        return {k: v.value for k, v in self._states.items()}

    def forget(self, client_order_id: str) -> None:
        self._states.pop(client_order_id, None)


__all__ = [
    "ALLOWED_TRANSITIONS", "IllegalTransition", "OrderStateMachine",
]

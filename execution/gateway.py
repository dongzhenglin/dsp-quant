# -*- coding: utf-8 -*-
r"""execution/gateway.py — 交易网关抽象（借鉴 vnpy `trader/gateway.py`）

═══ 为什么（2026-11-28，vnpy 评审 P0-3）═══
DSH 的 paper/execution 各自直连 SQLite，没有统一交易接口；未来接 QMT/PTrade/XTP 要重写策略。
vnpy 的 `BaseGateway` 把"连接/订阅/报单/撤单/查询 + 回调"抽成一层，策略只依赖这层。
本模块给出**最小抽象**（A 股口径，去掉期货/期权字段）：
  · `BaseGateway.connect/close/subscribe/send_order/cancel_order/query_position/query_account`；
  · 回调事件 `order/trade/position/account/log`，用 `on(event, fn)` 注册；
  · `send_order(req) -> order_id`；req 为 dict（code/side/price/qty/prev_close）。
具体实现见 `execution/paper_gateway.py`。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict


class BaseGateway(ABC):
    def __init__(self, name: str = "gateway"):
        self.name = str(name)
        self._callbacks = defaultdict(list)
        self.connected = False

    # ---------- 回调 ----------
    def on(self, event: str, fn) -> None:
        self._callbacks[str(event)].append(fn)

    def emit(self, event: str, data=None) -> None:
        for fn in list(self._callbacks.get(str(event), [])):
            try:
                fn(data)
            except Exception:                                    # noqa: BLE001
                pass

    # ---------- 生命周期 ----------
    @abstractmethod
    def connect(self, setting: dict | None = None) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def subscribe(self, codes) -> None: ...

    # ---------- 交易 ----------
    @abstractmethod
    def send_order(self, req: dict) -> str: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool: ...

    @abstractmethod
    def query_position(self) -> list: ...

    @abstractmethod
    def query_account(self) -> dict: ...

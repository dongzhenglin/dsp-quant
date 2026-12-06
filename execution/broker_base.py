# -*- coding: utf-8 -*-
"""
execution/broker_base.py — 券商适配器接口

执行层对上层只暴露这一组方法；换券商 = 换一个适配器实现，上层代码不动。
当前已实现：PaperBroker（模拟盘）。待接：TDX / QMT（需券商端权限）。

约定：
- 所有方法**同步阻塞**，由派单队列的工作线程调用（不在主线程里跑）
- 适配器不得吞异常：失败要么抛 BrokerError，要么在返回值里显式标注失败
- 代码入参一律是 DSHQuant 后缀式（先过 codes.normalize 再交给本层）
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional

from .order_types import BrokerOrder, OrderRequest


class BrokerError(Exception):
    """券商交互失败（网络/柜台/参数）。"""


class BrokerNotReady(BrokerError):
    """券商连接不可用（未登录/未启动/权限不足）。"""


@dataclass
class CancelResult:
    """撤单请求结果。

    注意语义：accepted=True 只表示**撤单请求已被受理**，
    不代表委托已撤销；最终状态以 query_orders / 回调为准。
    """
    accepted: bool
    message: str = ""
    code: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class Position:
    """持仓。available 为可卖数量（T+1 下的关键字段）。"""
    code: str
    qty: int
    available: int = 0
    avg_cost: float = 0.0

    def to_dict(self) -> dict:
        return {"code": self.code, "qty": self.qty,
                "available": self.available, "avg_cost": self.avg_cost}


class BrokerAdapter(ABC):
    """券商适配器基类。"""

    #: 适配器名（落库/日志用）
    name: str = "base"

    @abstractmethod
    def is_ready(self) -> bool:
        """连接/登录/权限是否就绪。"""

    @abstractmethod
    def place_order(self, req: OrderRequest) -> BrokerOrder:
        """提交委托。失败抛 BrokerError，不要返回静默的成功。"""

    @abstractmethod
    def cancel_order(self, broker_order_id: str, code: str = "") -> CancelResult:
        """请求撤单。accepted 仅代表请求被受理。"""

    @abstractmethod
    def query_orders(self, code: str = "") -> List[BrokerOrder]:
        """查询当日委托（用于对账）。"""

    @abstractmethod
    def query_positions(self) -> List[Position]:
        """查询持仓（含可卖数量）。"""

    @abstractmethod
    def last_price(self, code: str) -> Optional[float]:
        """取最新价；取不到返回 None（**不要返回 0 假装成功**）。"""

    # ---------- 可选能力 ----------
    def last_price_with_date(self, code: str):
        """取最新价与其行情日期 (price, date_str)。默认只返回价格、日期为 None。"""
        px = self.last_price(code)
        return (px, None) if px else (None, None)

    def close(self) -> None:
        """释放连接（可选实现）。"""
        return None

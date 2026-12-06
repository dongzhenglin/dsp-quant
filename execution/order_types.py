# -*- coding: utf-8 -*-
"""
execution/order_types.py — 执行层基础类型

⚠️ 命名注意：本模块原名 types.py，会**遮蔽标准库的 types 模块**
（直接运行 `python execution/xxx.py` 时 sys.path[0] 即 execution/，
于是 `import types` 命中本文件，导致 enum/dataclasses 等全线 ImportError）。
故改名 order_types.py。**该包内不要再出现与标准库同名的模块名。**

执行层与「选股 / 风控」分层：本包只负责把一个已经决定好的下单意图
可靠地送到券商并跟踪到终态。它不产生交易信号，也不判断该不该买。

设计要点：
- 状态枚举与券商无关，各适配器负责把自家状态码映射进来
- 所有 dataclass 提供 to_dict()，便于落库与 API 序列化
- 终态判定集中在此，避免各处各写一份
"""
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import List, Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def now_iso() -> str:
    """统一的本地时间戳（秒级）。"""
    return datetime.now().isoformat(timespec="seconds")


#: API 契约版本。`/api/live/execution*`（读）与 `/api/execution/*`（写）共用，
#: 前端渲染前校验；不匹配时提示"升级中"而不是白屏。
SCHEMA_VERSION = "1.0"


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class PriceType(int, Enum):
    """价格类型。数值与通达信 tqcenter 口径一致，便于适配器直译。"""
    LIMIT = 0        # 限价（自填价）
    MARKET = 1       # 市价
    LIMIT_UP = 2     # 涨停价
    LIMIT_DOWN = 3   # 跌停价


class OrderStatus(str, Enum):
    """订单状态。含 CANCELLING / CANCEL_FAILED，以支持「撤单失败可重试」。"""
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIAL_FILL = "partial_fill"
    FILLED = "filled"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    PARTIAL_CANCELLED = "partial_cancelled"
    CANCEL_FAILED = "cancel_failed"
    REJECTED = "rejected"
    EXPIRED = "expired"


#: 终态：到达后不再变化，跟踪器可将其归档
TERMINAL_STATES = frozenset({
    OrderStatus.FILLED,
    OrderStatus.CANCELLED,
    OrderStatus.PARTIAL_CANCELLED,
    OrderStatus.REJECTED,
    OrderStatus.EXPIRED,
})

#: 未终结、仍可能成交的状态（撤单超时判定只针对这些）
OPEN_STATES = frozenset({
    OrderStatus.PENDING,
    OrderStatus.SUBMITTED,
    OrderStatus.PARTIAL_FILL,
    OrderStatus.CANCELLING,
    OrderStatus.CANCEL_FAILED,
})


@dataclass
class OrderRequest:
    """一次下单意图（执行层的输入）。"""
    client_order_id: str              # 调用方生成的幂等键，全局唯一
    code: str                         # 标的代码，统一后缀式（见 codes.py）
    side: str                         # "buy" | "sell"
    qty: int                          # 股数
    price_type: int = PriceType.LIMIT.value
    price: Optional[float] = None
    reason: str = ""                  # 下单原因（人工可读，落库便于归因）
    plan_id: str = ""                 # 所属计划，用于幂等与批量归因
    # 以下两项供"成交后自动挂止损"使用（由入场决策带下来，不在执行层推断）
    otype: str = ""                   # 机会类型（value/breakout/reversal/...）
    pivot_price: Optional[float] = None   # 突破点/前高

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BrokerOrder:
    """券商返回的订单事实（执行层的输出）。"""
    client_order_id: str = ""
    broker_order_id: str = ""         # 券商委托号
    code: str = ""
    side: str = ""
    status: str = OrderStatus.PENDING.value
    filled_qty: int = 0
    filled_price: float = 0.0
    requested_qty: int = 0
    message: str = ""
    raw: dict = field(default_factory=dict)   # 适配器原始返回，便于排障

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PlanOrder:
    """计划中的单笔指令。"""
    code: str
    side: str
    qty: int
    price_type: int = PriceType.LIMIT.value
    price: Optional[float] = None
    reason: str = ""
    pivot_price: Optional[float] = None   # 突破点/前高（buy 时用于挂支撑止损）

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TradePlan:
    """一次调仓计划：卖单先于买单执行，卖出现金用于买入。"""
    plan_id: str
    orders: List[PlanOrder] = field(default_factory=list)
    account: str = ""
    source: str = ""
    otype: str = ""                   # 机会类型：决定成交后用哪套差异化止损
    created_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "account": self.account,
            "source": self.source,
            "otype": self.otype,
            "created_at": self.created_at,
            "orders": [o.to_dict() if hasattr(o, "to_dict") else dict(o)
                       for o in self.orders],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "TradePlan":
        out = []
        for o in (d.get("orders") or []):
            out.append(o if isinstance(o, PlanOrder) else PlanOrder(**o))
        return cls(
            plan_id=str(d.get("plan_id") or ""),
            account=str(d.get("account") or ""),
            source=str(d.get("source") or ""),
            otype=str(d.get("otype") or ""),
            created_at=str(d.get("created_at") or now_iso()),
            orders=out,
        )


if __name__ == "__main__":
    print("=== order_types 自测 ===")
    print("PriceType.MARKET =", int(PriceType.MARKET.value))
    assert PriceType.MARKET.value == 1
    assert OrderStatus.FILLED in TERMINAL_STATES
    assert OrderStatus.CANCELLING in OPEN_STATES
    p = TradePlan(plan_id="T1", orders=[PlanOrder(code="600519.SH", side="buy", qty=100)])
    d = p.to_dict()
    p2 = TradePlan.from_dict(d)
    assert p2.plan_id == "T1" and p2.orders[0].code == "600519.SH"
    assert OrderRequest("c1", "600519.SH", "buy", 100).to_dict()["qty"] == 100
    print("往返序列化 PASS, 状态集合正确")
    print("\n自测 PASS ✅")

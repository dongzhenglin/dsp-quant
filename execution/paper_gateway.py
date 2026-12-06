# -*- coding: utf-8 -*-
r"""execution/paper_gateway.py — 本地模拟交易网关（OMS + 订单风控 + 撮合）

═══ 定位（vnpy 评审 P0-3）═══
`BaseGateway` 的本地实现：报单走 `strategy/oms.py`（状态机/活动委托/冻结），
下单前过 `risk/order_rules.py`（活动委托/当日笔数/重复/单笔/价格），撮合按传入价格（收盘/5m bar）。
策略只依赖 `BaseGateway`，未来换 QMT/PTrade/XTP 网关即可。

用法：
    gw = PaperGateway(account="paper", risk_cfg={"max_daily_orders": 100})
    gw.on("trade", lambda t: print(t))
    oid = gw.send_order({"code": "600519.SH", "side": "buy", "price": 10.0, "qty": 100})
    gw.match("600519.SH", 10.05)        # 按 10.05 撮合（或 send_order(fill=True) 立即全成）
    gw.query_position()
"""
from __future__ import annotations

import time

from execution.gateway import BaseGateway
from risk import order_rules as rules
from strategy import oms


class PaperGateway(BaseGateway):
    def __init__(self, account: str = "paper", db_path=None, risk_cfg: dict | None = None,
                 strategy: str = "manual", known_codes=None):
        super().__init__("paper")
        self.account = str(account)
        self.strategy = str(strategy)
        self.risk_cfg = dict(risk_cfg or {})
        self.known_codes = known_codes
        self.con = oms.connect(db_path)
        oms.init(self.con)
        rules.counters_init(self.con)
        self._recent = []                     # [(code, side, price, ts)]

    # ---------- 生命周期 ----------
    def connect(self, setting: dict | None = None) -> None:
        self.connected = True
        self.emit("log", {"gateway": self.name, "msg": "paper connected"})

    def close(self) -> None:
        self.connected = False
        try:
            self.con.close()
        except Exception:                                        # noqa: BLE001
            pass
        self.emit("log", {"gateway": self.name, "msg": "paper closed"})

    def subscribe(self, codes) -> None:
        self.emit("log", {"gateway": self.name, "msg": "subscribe %s" % (codes,)})

    # ---------- 交易 ----------
    def send_order(self, req: dict) -> str:
        code = str(req.get("code") or "")
        side = str(req.get("side") or "").lower()
        price = float(req.get("price") or 0.0)
        qty = float(req.get("qty") or 0.0)
        today = str(req.get("date") or time.strftime("%Y-%m-%d"))[:10]
        od, cd = rules.counters_get(self.con, self.account, today)
        ok, reasons = rules.check_order(
            code, side, price, qty, prev_close=req.get("prev_close"),
            known_codes=self.known_codes,
            active_count=len(oms.active_orders(self.con, self.account)),
            daily_orders=od, daily_cancels=cd, recent_orders=self._recent,
            cfg=self.risk_cfg)
        if not ok:
            raise rules.OrderRejected(reasons)
        oid = oms.submit(self.con, self.account, self.strategy, code, side, price, qty)
        rules.counters_bump(self.con, self.account, today, "orders")
        self._recent.append((code, side, price, time.time()))
        self.emit("order", self.get_order(oid))
        if req.get("fill", True):
            self.match(code, price, qty=None, order_id=oid)
        return oid

    def match(self, code: str, price: float, qty: float | None = None, order_id: str | None = None) -> int:
        """按给定价格撮合该标的的活动委托（买家 price<=限价，卖家 price>=限价），返回成交笔数。"""
        n = 0
        for o in oms.active_orders(self.con, self.account):
            if o["code"] != str(code):
                continue
            if order_id and o["order_id"] != order_id:
                continue
            if o["side"] == "buy" and price > float(o["price"]) + 1e-9:
                continue
            if o["side"] == "sell" and price < float(o["price"]) - 1e-9:
                continue
            left = float(o["qty"]) - float(o["traded"])
            q = left if qty is None else min(left, float(qty))
            if q <= 0:
                continue
            fee = price * q * 0.00026 + (price * q * 0.0005 if o["side"] == "sell" else 0.0)
            oms.fill(self.con, o["order_id"], q, price, fee=fee)
            n += 1
            self.emit("order", self.get_order(o["order_id"]))
            self.emit("trade", {"order_id": o["order_id"], "code": code, "side": o["side"],
                                "price": price, "qty": q, "fee": fee})
            self.emit("position", self.query_position())
        return n

    def cancel_order(self, order_id: str) -> bool:
        ok = oms.cancel(self.con, order_id)
        if ok:
            today = time.strftime("%Y-%m-%d")
            rules.counters_bump(self.con, self.account, today, "cancels")
            self.emit("order", self.get_order(order_id))
        return ok

    # ---------- 查询 ----------
    def get_order(self, order_id: str) -> dict:
        r = oms._get(self.con, order_id)
        return dict(zip(("order_id", "account", "strategy", "code", "side", "price",
                         "qty", "status", "traded"), r))

    def query_position(self) -> list:
        return oms.positions(self.con, self.account)

    def query_account(self) -> dict:
        pos = self.query_position()
        return {"account": self.account, "positions": len(pos),
                "market_value": sum(p["qty"] * p["avg_cost"] for p in pos)}

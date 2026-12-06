# -*- coding: utf-8 -*-
r"""risk/order_rules.py — 订单级事前风控（借鉴 vnpy_riskmanager 五条规则）

═══ 为什么（2026-11-28，vnpy 评审 P0-2）═══
本仓 `RiskAgent` 是**策略级**风控（熔断→回撤→单笔→集中度→行业→总仓位）；
vnpy_riskmanager 补的是**订单级**：活动委托上限、当日委托/撤单笔数、重复报单、单笔数量、价格合法性。
这些规则防的是"乌龙指/程序死循环/重复下单"，与策略判断无关。

五条（A 股口径）：
  1. `validity`   ：code 形如 600519.SH、买卖方向合法、买入数量 100 股整数倍（卖出允许零股）；
  2. `price`      ：价格 > 0、0.01 的整数倍、若给 prev_close 则须在涨跌停内；
  3. `size`       ：单笔数量 ≤ max_order_qty、单笔金额 ≤ max_order_value；
  4. `active`     ：活动委托数 < max_active；
  5. `daily`      ：当日委托笔数 < max_daily_orders、当日撤单笔数 < max_daily_cancels；
  6. `duplicate`  ：同 (code, side, price) 在 dup_window_sec 内重复 ⇒ 拒。

返回 `(ok, reasons)`；`OrderRejected` 供调用方 raise。
计数器表 `order_counters(account,date,orders,cancels)` 由 `counters_*` 维护（跨日自动重置）。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")

DEFAULTS = {
    "max_active": 20,
    "max_daily_orders": 200,
    "max_daily_cancels": 50,
    "max_order_qty": 100_000,
    "max_order_value": 1_000_000.0,
    "dup_window_sec": 10.0,
    "price_limit_pct": 0.10,
    "lot": 100,
    "tick": 0.01,
}


class OrderRejected(Exception):
    def __init__(self, reasons):
        self.reasons = list(reasons or [])
        super().__init__("；".join(self.reasons))


def _cfg(cfg=None) -> dict:
    out = dict(DEFAULTS)
    if cfg:
        out.update({k: v for k, v in cfg.items() if v is not None})
    return out


def check_order(code: str, side: str, price: float, qty: float, *,
                prev_close: float | None = None, known_codes=None,
                active_count: int = 0, daily_orders: int = 0, daily_cancels: int = 0,
                recent_orders=(), now: float | None = None, cfg: dict | None = None):
    """返回 (ok, reasons)。recent_orders: [(code, side, price, ts_epoch), ...]"""
    c = _cfg(cfg)
    reasons = []
    code = str(code or "")
    side = str(side or "").lower()
    try:
        price = float(price)
        qty = float(qty)
    except (TypeError, ValueError):
        return False, ["参数非数值"]

    if side not in ("buy", "sell"):
        reasons.append("方向必须是 buy/sell")
    if qty <= 0:
        reasons.append("数量必须 > 0")
    if not CODE_RE.match(code):
        reasons.append("代码格式非法（应为 600519.SH）")
    elif known_codes is not None and code not in known_codes:
        reasons.append("标的不在已知清单：%s" % code)
    if side == "buy" and qty > 0 and abs(qty / c["lot"] - round(qty / c["lot"])) > 1e-9:
        reasons.append("买入数量必须是 %d 股整数倍" % c["lot"])

    if price <= 0:
        reasons.append("价格必须 > 0")
    else:
        if abs(price / c["tick"] - round(price / c["tick"])) > 1e-6:
            reasons.append("价格必须是 %.2f 的整数倍" % c["tick"])
        if prev_close:
            pc = float(prev_close)
            hi, lo = round(pc * (1 + c["price_limit_pct"]), 2), round(pc * (1 - c["price_limit_pct"]), 2)
            if not (lo - 1e-9 <= price <= hi + 1e-9):
                reasons.append("价格 %.2f 超出涨跌停 [%.2f, %.2f]" % (price, lo, hi))

    if qty > c["max_order_qty"]:
        reasons.append("单笔数量 %s > 上限 %s" % (qty, c["max_order_qty"]))
    if price * qty > c["max_order_value"]:
        reasons.append("单笔金额 %.0f > 上限 %.0f" % (price * qty, c["max_order_value"]))

    if active_count >= c["max_active"]:
        reasons.append("活动委托 %d ≥ 上限 %d" % (active_count, c["max_active"]))
    if daily_orders >= c["max_daily_orders"]:
        reasons.append("当日委托 %d ≥ 上限 %d" % (daily_orders, c["max_daily_orders"]))
    if daily_cancels >= c["max_daily_cancels"]:
        reasons.append("当日撤单 %d ≥ 上限 %d" % (daily_cancels, c["max_daily_cancels"]))

    t = float(now) if now is not None else datetime.now().timestamp()
    for rc, rs, rp, rt in recent_orders or ():
        if str(rc) == code and str(rs).lower() == side and abs(float(rp) - price) < c["tick"] / 2 \
                and (t - float(rt)) <= c["dup_window_sec"]:
            reasons.append("重复报单（%ds 内同价同向）" % int(c["dup_window_sec"]))
            break
    return (not reasons), reasons


def counters_init(con: sqlite3.Connection) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS order_counters("
                "account TEXT, date TEXT, orders INTEGER DEFAULT 0, cancels INTEGER DEFAULT 0, "
                "PRIMARY KEY(account, date))")
    con.commit()


def counters_get(con, account: str, date: str) -> tuple:
    row = con.execute("SELECT orders, cancels FROM order_counters WHERE account=? AND date=?",
                      (str(account), str(date)[:10])).fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def counters_bump(con, account: str, date: str, field: str = "orders", n: int = 1) -> None:
    if field not in ("orders", "cancels"):
        raise ValueError("field 只能是 orders/cancels")
    d = str(date)[:10]
    con.execute("INSERT INTO order_counters(account,date,orders,cancels) VALUES (?,?,0,0) "
                "ON CONFLICT(account,date) DO NOTHING", (str(account), d))
    con.execute("UPDATE order_counters SET %s=%s+? WHERE account=? AND date=?" % (field, field),
                (int(n), str(account), d))
    con.commit()

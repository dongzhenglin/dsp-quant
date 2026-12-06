# -*- coding: utf-8 -*-
r"""strategy/subaccounts.py — 策略子账户 / 每日盈亏（借鉴 vnpy portfolio_manager）

═══ 为什么（2026-11-28，vnpy 评审 P1-2）═══
DSH 的 paper 账户只有一个；OMS 订单有 `strategy` 字段，但没有"每策略子账户"的
订单数/成交/已实现盈亏/当日现金流。vnpy portfolio_manager 以"策略组合"为子账户做这件事。
本模块基于 `strategy/oms.py` 的 orders/fills（按 `strategy` 分组）给最小子账户视图：
  · `fills_of(con, account, strategy, ...)`；
  · `realized_pnl(...)`：FIFO 配对后的已实现盈亏（复用 `backtest/trades.pair_trades`）；
  · `daily(...)`：某日各策略的委托数/成交笔数/现金流/已实现盈亏；
  · `summary(...)`：累计视图。

边界：**已实现盈亏**只算平仓（FIFO），不含浮动盈亏；现金流 = 卖出收入 - 买入支出（含费）。
"""
from __future__ import annotations

from backtest.trades import pair_trades, trade_stats


def fills_of(con, account: str, strategy: str | None = None,
             date_from: str | None = None, date_to: str | None = None) -> list:
    q = ("SELECT f.fill_id, f.ts, f.code, f.side, f.price, f.qty, f.fee, o.strategy "
         "FROM fills f JOIN orders o ON o.order_id=f.order_id WHERE o.account=?")
    args = [str(account)]
    if strategy:
        q += " AND o.strategy=?"
        args.append(str(strategy))
    if date_from:
        q += " AND substr(f.ts,1,10)>=?"
        args.append(str(date_from)[:10])
    if date_to:
        q += " AND substr(f.ts,1,10)<=?"
        args.append(str(date_to)[:10])
    q += " ORDER BY f.ts"
    out = []
    for fid, ts, code, side, price, qty, fee, strat in con.execute(q, args):
        out.append({"fill_id": fid, "date": str(ts)[:10], "code": code, "side": side,
                    "price": float(price), "qty": float(qty), "fee": float(fee or 0.0),
                    "strategy": strat})
    return out


def _pair(fills):
    # pair_trades 需要 date/code/side/qty/price/fee
    return pair_trades([{k: f[k] for k in ("date", "code", "side", "qty", "price", "fee")}
                        for f in fills])


def realized_pnl(con, account: str, strategy: str | None = None,
                 date_from: str | None = None, date_to: str | None = None) -> float:
    ts = _pair(fills_of(con, account, strategy, date_from, date_to))
    return round(sum(t["pnl"] for t in ts), 6)


def cashflow(con, account: str, strategy: str | None = None,
             date_from: str | None = None, date_to: str | None = None) -> float:
    cf = 0.0
    for f in fills_of(con, account, strategy, date_from, date_to):
        amt = f["price"] * f["qty"]
        cf += (amt - f["fee"]) if f["side"] == "sell" else -(amt + f["fee"])
    return round(cf, 6)


def daily(con, account: str, date: str, strategies) -> list:
    """某日各策略：委托数 / 成交笔数 / 现金流 / 已实现盈亏。"""
    d = str(date)[:10]
    rows = []
    for s in strategies:
        n_orders = con.execute("SELECT COUNT(*) FROM orders WHERE account=? AND strategy=? "
                               "AND substr(ts,1,10)=?", (str(account), str(s), d)).fetchone()[0]
        # ★已实现盈亏必须用「截至当日」的全部成交做 FIFO（当日只有卖出、没有买入批次）
        all_fills = fills_of(con, account, s, None, d)
        ts = [t for t in _pair(all_fills) if str(t.get("exit_date"))[:10] == d]
        rows.append({"strategy": s, "date": d, "orders": int(n_orders),
                     "fills": len([f for f in all_fills if f["date"] == d]),
                     "cashflow": cashflow(con, account, s, d, d),
                     "realized_pnl": round(sum(t["pnl"] for t in ts), 6)})
    return rows


def summary(con, account: str, strategies) -> list:
    rows = []
    for s in strategies:
        fills = fills_of(con, account, s)
        ts = _pair(fills)
        st = trade_stats(ts)
        rows.append({"strategy": s, "fills": len(fills), "closed": st["n"],
                     "win_rate": st["win_rate"], "profit_factor": st["profit_factor"],
                     "realized_pnl": st["total_pnl"], "cashflow": cashflow(con, account, s)})
    return rows

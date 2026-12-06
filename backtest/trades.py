# -*- coding: utf-8 -*-
r"""backtest/trades.py — 逐笔交易配对（FIFO）与交易级统计

═══ 为什么（2026-11-28，vnpy 评审 P1-3）═══
`bt_report.compute_metrics` 有年化/Sharpe/Sortino/Calmar/VaR，但**没有"逐笔交易"**：
胜率只有日胜率，盈亏比/持仓天数/单笔期望都算不出来。
vnpy cta_backtester 的 statistics 会把委托/成交配对成 round-trip。本模块补最小实现：
  · `pair_trades(fills)`：按 code 做 FIFO 配对，输出已平仓交易（entry/exit/qty/pnl/pct/hold_days/fee）；
  · `trade_stats(trades)`：n / win_rate / profit_factor / avg_win / avg_loss / expectancy / avg_hold_days。

输入 fills：`[{date, code, side, qty, price, fee}]`（side=buy/sell；fee 可缺省）。
边界：只支持多头（A 股股票；先买后卖），卖出超过持仓的成交会明确报出来（不静默吞）。
"""
from __future__ import annotations

from collections import defaultdict, deque


def pair_trades(fills) -> list:
    lots = defaultdict(deque)          # code -> deque[[qty, price, date, fee_per_share]]
    trades, issues = [], []
    for f in sorted(fills, key=lambda x: (str(x.get("date") or ""), str(x.get("code") or ""))):
        code = str(f.get("code") or "")
        side = str(f.get("side") or "").lower()
        qty = float(f.get("qty") or 0.0)
        price = float(f.get("price") or 0.0)
        fee = float(f.get("fee") or 0.0)
        d = str(f.get("date") or "")[:10]
        if qty <= 0 or price <= 0 or not code:
            continue
        if side == "buy":
            lots[code].append([qty, price, d, fee / qty if qty else 0.0])
            continue
        if side != "sell":
            continue
        left = qty
        sell_fee_ps = fee / qty if qty else 0.0
        while left > 1e-9 and lots[code]:
            lot = lots[code][0]
            take = min(lot[0], left)
            pnl = (price - lot[1]) * take - (lot[3] + sell_fee_ps) * take
            trades.append({"code": code, "entry_date": lot[2], "exit_date": d,
                           "qty": round(take, 6), "entry_price": lot[1], "exit_price": price,
                           "pnl": round(pnl, 6),
                           "pct": round((price / lot[1] - 1.0) if lot[1] else 0.0, 6),
                           "hold_days": _days(lot[2], d), "fee": round((lot[3] + sell_fee_ps) * take, 6)})
            lot[0] -= take
            left -= take
            if lot[0] <= 1e-9:
                lots[code].popleft()
        if left > 1e-9:
            issues.append({"code": code, "date": d, "unmatched_sell_qty": round(left, 6)})
    return trades if not issues else _TradesWithIssues(trades, issues)


class _TradesWithIssues(list):
    def __init__(self, trades, issues):
        super().__init__(trades)
        self.issues = issues


def _days(a: str, b: str) -> int:
    from datetime import datetime
    try:
        return max(0, (datetime.strptime(b[:10], "%Y-%m-%d") - datetime.strptime(a[:10], "%Y-%m-%d")).days)
    except Exception:                                            # noqa: BLE001
        return 0


def trade_stats(trades) -> dict:
    ts = list(trades or [])
    n = len(ts)
    if not n:
        return {"n": 0, "win_rate": 0.0, "profit_factor": 0.0, "avg_win": 0.0,
                "avg_loss": 0.0, "expectancy": 0.0, "avg_hold_days": 0.0, "total_pnl": 0.0,
                "total_fee": 0.0}
    wins = [t["pnl"] for t in ts if t["pnl"] > 0]
    losses = [t["pnl"] for t in ts if t["pnl"] < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    return {"n": n, "win_rate": round(len(wins) / n, 6),
            "profit_factor": (round(pf, 6) if pf != float("inf") else "inf"),
            "avg_win": round(sum(wins) / len(wins), 6) if wins else 0.0,
            "avg_loss": round(sum(losses) / len(losses), 6) if losses else 0.0,
            "expectancy": round(sum(t["pnl"] for t in ts) / n, 6),
            "avg_hold_days": round(sum(t["hold_days"] for t in ts) / n, 2),
            "total_pnl": round(sum(t["pnl"] for t in ts), 6),
            "total_fee": round(sum(t["fee"] for t in ts), 6)}

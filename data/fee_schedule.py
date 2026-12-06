# -*- coding: utf-8 -*-
r"""data/fee_schedule.py — A 股交易成本按「成交日期 × 市场」分段（唯一实现）

═══ 为什么（2026-11-21，借鉴 khQuant `khTrade.py:512-547`）═══
回测一直用**一个常数** `0.00026 + 0.0005 + 0.001`（佣金万2.6 + 印花税0.05% + 滑点0.1%），
但**印花税 2023-08-28 起才从 0.1% 降到 0.05%** ⇒ 2019~2023 的卖出成本被**低估 0.05pp/边**；
过户费也按沪/深/北 × 三个时段不同。bt_report 早已把这条列为「已知近似」，本模块把它做对。

**口径（中国结算/交易所，2026-11-21 复核）**
| 费目 | 规则 |
|---|---|
| 佣金 | 万 2.6 / 边（最低 5 元忽略，回测为比例成本） |
| 印花税 | **卖出**单边：< 2023-08-28 = 0.1%；≥ 2023-08-28 = 0.05% |
| 过户费 | 沪：<2015-07-09 0.03%；2015-07-09~2022-04-28 0.002%；≥2022-04-29 0.001% |
|  | 深：<2015-07-09 0.00255%；2015-07-09~2022-04-28 0.002%；≥2022-04-29 0.001% |
|  | 北：<2022-04-29 0.025%；≥2022-04-29 0.001% |
| 滑点 | 0.1% / 边（本仓既有约定） |

模块只给函数，**不改任何调用方**；调用方按 `config/params.yaml::backtest.cost_model`
（`by_date` 默认 / `flat` 回旧口径）自行选择。
"""
from __future__ import annotations

from datetime import date

__all__ = ["COMMISSION", "SLIPPAGE", "stamp_tax", "transfer_fee",
           "one_side_cost", "round_trip_cost", "coerce_rate", "net_profit_floor",
           "locks_net_profit", "selftest"]

COMMISSION = 0.00026          # 佣金（每边）
SLIPPAGE = 0.001              # 滑点（每边）
STAMP_CUT_DATE = "2023-08-28"  # 印花税减半生效日
STAMP_BEFORE, STAMP_AFTER = 0.001, 0.0005


def _d(x) -> str:
    return str(x)[:10]


def stamp_tax(trade_date) -> float:
    """卖出印花税（按成交日）"""
    return STAMP_AFTER if _d(trade_date) >= STAMP_CUT_DATE else STAMP_BEFORE


def transfer_fee(trade_date, market="SH") -> float:
    """过户费（每边，按成交日 × 市场）"""
    d, m = _d(trade_date), str(market or "SH").upper()
    if m == "BJ":
        return 0.00025 if d < "2022-04-29" else 0.00001
    if m == "SH":
        if d < "2015-07-09":
            return 0.0003
        return 0.00002 if d < "2022-04-29" else 0.00001
    # SZ（默认）
    if d < "2015-07-09":
        return 0.0000255
    return 0.00002 if d < "2022-04-29" else 0.00001


def one_side_cost(trade_date, side="buy", market="SH") -> float:
    """单边成本：佣金 + 滑点 + 过户费 + （卖出时）印花税；market='MIX' 取沪/深/北均值。"""
    if str(market).upper() == "MIX":
        return sum(one_side_cost(trade_date, side, m) for m in ("SH", "SZ", "BJ")) / 3.0
    c = COMMISSION + SLIPPAGE + transfer_fee(trade_date, market)
    if str(side).lower() in ("sell", "s"):
        c += stamp_tax(trade_date)
    return c


def round_trip_cost(trade_date, market="SH") -> float:
    """一次完整换手（买 + 卖）的成本率；market='MIX' 时沪/深/北取均值。"""
    if str(market).upper() == "MIX":
        mk = ("SH", "SZ", "BJ")
        return sum(one_side_cost(trade_date, "buy", m) + one_side_cost(trade_date, "sell", m)
                   for m in mk) / len(mk)
    return one_side_cost(trade_date, "buy", market) + one_side_cost(trade_date, "sell", market)


def coerce_rate(value, default: float = 0.0) -> float:
    """把「费率」归一到小数（借鉴 QuantDinger `coerce_fee_rate`）。

    调用方常把 0.1（想表达 0.1%）当小数传进来 —— 若原值 > 0.05 且 <= 10，按百分数 ÷100；
    其余越界值（负/超大）回退 default 并夹到 [0, 0.05]。
    """
    try:
        v = float(value if value is not None else default)
    except (TypeError, ValueError):
        v = float(default)
    if v < 0:
        v = 0.0
    elif v > 10.0:
        v = float(default)
    elif v > 0.05:
        v = v / 100.0
    return min(v, 0.05)


def net_profit_floor(trade_date, buffer: float = 0.0) -> float:
    """**费后保本线**：一次完整换手的成本 + 缓冲；收益低于它 = 费后不赚钱。"""
    try:
        b = max(0.0, float(buffer or 0.0))
    except (TypeError, ValueError):
        b = 0.0
    return round_trip_cost(trade_date, "MIX") + b


def locks_net_profit(entry_price, exit_price, trade_date, side: str = "long",
                     buffer: float = 0.0) -> bool:
    """移动止盈/移动止损在**费后**是否真的锁定利润（QuantDinger 同款判据）。

    多头：exit >= entry * (1 + floor)；空头：exit <= entry * (1 - floor)。
    """
    try:
        e, x = float(entry_price), float(exit_price)
    except (TypeError, ValueError):
        return False
    if e <= 0 or x <= 0:
        return False
    floor = net_profit_floor(trade_date, buffer)
    if str(side).lower() in ("short", "sell"):
        return x <= e * (1.0 - floor)
    return x >= e * (1.0 + floor)


def selftest() -> list:
    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    chk("① 印花税 2023-08-25 = 0.1%", abs(stamp_tax("2023-08-25") - 0.001) < 1e-12)
    chk("② 印花税 2023-08-28 = 0.05%（减半生效日）", abs(stamp_tax("2023-08-28") - 0.0005) < 1e-12)
    chk("③ 过户费沪 2016 = 0.002%", abs(transfer_fee("2016-01-04", "SH") - 0.00002) < 1e-12)
    chk("④ 过户费沪 2023 = 0.001%", abs(transfer_fee("2023-01-03", "SH") - 0.00001) < 1e-12)
    chk("⑤ 过户费北 2020 = 0.025%", abs(transfer_fee("2020-01-02", "BJ") - 0.00025) < 1e-12)
    old = round_trip_cost("2019-06-03", "SH")
    new = round_trip_cost("2024-06-03", "SH")
    chk("⑥ 2019 往返成本比 2024 高 ≈ 0.05pp（印花税差 0.05%，另加过户费时段差 ~0.002%）",
        old > new and abs((old - new) - (STAMP_BEFORE - STAMP_AFTER)) <= 3e-5,
        {"2019": round(old, 6), "2024": round(new, 6),
         "diff": round(old - new, 6)})
    # 新口径：印花税只在卖出收一次 ⇒ 2024 = 2*(佣金+滑点+过户费) + 0.05%
    _expect = 2 * (COMMISSION + SLIPPAGE + 0.00001) + STAMP_AFTER
    chk("⑦ 2024 往返 = 2×(佣金+滑点+过户费) + 卖出印花税 0.05%",
        abs(new - _expect) < 1e-9,
        {"got": round(new, 6), "expect": round(_expect, 6),
         "旧常数往返": round(2 * (0.00026 + 0.0005 + 0.001), 6)})
    return out


def _main() -> int:
    tests = selftest()
    bad = 0
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())

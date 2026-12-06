# -*- coding: utf-8 -*-
r"""validation/test_trade_pairing.py — ★2026-11-28 P1-3：逐笔交易配对（FIFO）+ 交易级统计

断言
----
  A1 买 100@10 → 卖 60@12 / 卖 40@9 ⇒ 两笔：+120 / -40
  A2 多批买入 FIFO：100@10 + 100@11，卖 150@12 ⇒ 100@10 与 50@11 两笔
  A3 卖出超过持仓 ⇒ issues 明确报出（不静默吞）
  A4 trade_stats：n/win_rate/profit_factor/avg_win/avg_loss/expectancy
  A5 空输入 ⇒ 全 0，不崩
  B1 接线：bt_report 可调用（本组已登记 README）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_trade_pairing.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 逐笔配对组 ==")
from backtest.trades import pair_trades, trade_stats             # noqa: E402

fills = [
    {"date": "2026-01-05", "code": "600519.SH", "side": "buy", "qty": 100, "price": 10.0},
    {"date": "2026-01-10", "code": "600519.SH", "side": "sell", "qty": 60, "price": 12.0},
    {"date": "2026-01-20", "code": "600519.SH", "side": "sell", "qty": 40, "price": 9.0},
]
ts = pair_trades(fills)
check("A1 两笔 round-trip：+120 / -40",
      len(ts) == 2 and round(ts[0]["pnl"], 2) == 120.0 and round(ts[1]["pnl"], 2) == -40.0
      and ts[0]["hold_days"] == 5 and ts[1]["hold_days"] == 15,
      [(t["pnl"], t["hold_days"]) for t in ts])

f2 = [
    {"date": "2026-02-02", "code": "000001.SZ", "side": "buy", "qty": 100, "price": 10.0},
    {"date": "2026-02-03", "code": "000001.SZ", "side": "buy", "qty": 100, "price": 11.0},
    {"date": "2026-02-10", "code": "000001.SZ", "side": "sell", "qty": 150, "price": 12.0},
]
t2 = pair_trades(f2)
check("A2 FIFO：100@10 + 50@11",
      len(t2) == 2 and round(t2[0]["pnl"], 2) == 200.0 and round(t2[1]["pnl"], 2) == 50.0,
      [(t["entry_price"], t["qty"], t["pnl"]) for t in t2])

f3 = [{"date": "2026-03-02", "code": "600000.SH", "side": "sell", "qty": 100, "price": 8.0}]
t3 = pair_trades(f3)
check("A3 无对应买入的卖出 ⇒ issues 报出",
      list(t3) == [] and getattr(t3, "issues", []) and t3.issues[0]["unmatched_sell_qty"] == 100,
      getattr(t3, "issues", None))

st = trade_stats(ts)
check("A4 统计：n=2 / 胜率 .5 / PF=3 / 期望 40",
      st["n"] == 2 and st["win_rate"] == 0.5 and st["profit_factor"] == 3.0
      and st["avg_win"] == 120.0 and st["avg_loss"] == -40.0 and st["expectancy"] == 40.0,
      st)

check("A5 空输入不崩", trade_stats([])["n"] == 0)
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 已登记 README", "test_trade_pairing.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

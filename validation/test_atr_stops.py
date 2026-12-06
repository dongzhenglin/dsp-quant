# -*- coding: utf-8 -*-
r"""validation/test_atr_stops.py — ★2026-11-28 P0-1：ATR 止损/止盈/移动保护

断言
----
  A1 `true_range/atr`：恒定波幅下 TR=2、ATR=2
  A2 n×ATR 止损：买入 100、ATR≈1、收盘 96 ⇒ atr_stop_loss
  A3 n×ATR 止盈：收盘 104 ⇒ atr_stop_win
  A4 利润保护：峰值 108 回撤到 103、trail_n=2 ⇒ atr_trailing
  A5 单日跌幅 > 1.5×ATR ⇒ atr_day_drop
  A6 无信号：收盘 100.4 ⇒ []
  B1 接线：`take_profit_check.check_position(use_atr=True)` 带 ATR 信号；默认关闭不带
  B2 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_atr_stops.py
"""
import io
import sys
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 ATR 止损组 ==")
from risk.atr_stops import true_range, atr, atr_stop_signals     # noqa: E402


def mk(closes):
    return pd.DataFrame({"date": pd.bdate_range("2026-01-05", periods=len(closes)).strftime("%Y-%m-%d"),
                         "open": closes, "high": [c + 0.5 for c in closes],
                         "low": [c - 0.5 for c in closes], "close": closes})


flat = pd.DataFrame({"date": pd.bdate_range("2026-01-05", periods=5).strftime("%Y-%m-%d"),
                     "open": [100] * 5, "high": [101] * 5, "low": [99] * 5, "close": [100] * 5})
check("A1 TR=2 / ATR=2（恒定波幅）",
      abs(float(true_range(flat).iloc[-1]) - 2.0) < 1e-9
      and abs(float(atr(flat, 14).iloc[-1]) - 2.0) < 1e-9)

b_loss = mk([100, 99.5, 96])
check("A2 n×ATR 止损", "atr_stop_loss" in [s["type"] for s in atr_stop_signals(b_loss, 100.0, "2026-01-05")])

b_win = mk([100, 102, 104])
check("A3 n×ATR 止盈", "atr_stop_win" in [s["type"] for s in atr_stop_signals(b_win, 100.0, "2026-01-05")])

b_trail = mk([100, 104, 108, 103])
check("A4 利润保护（峰值回撤）",
      "atr_trailing" in [s["type"] for s in atr_stop_signals(b_trail, 100.0, "2026-01-05",
                                                            cfg={"trail_n": 2.0})])

b_drop = mk([100, 100, 97])
check("A5 单日跌幅 > 1.5×ATR",
      "atr_day_drop" in [s["type"] for s in atr_stop_signals(b_drop, 100.0, "2026-01-05")])

check("A6 无信号 ⇒ []", atr_stop_signals(mk([100, 100.4]), 100.0, "2026-01-05") == [])

# B1 接线
import risk.take_profit_check as TPC                            # noqa: E402
_fake = mk([100, 100, 100, 100, 99.5, 96])
TPC._latest_bars = lambda code, n=120: _fake.copy()
TPC._lookup_otype = lambda code: {}
TPC._stock_name = lambda code: "测试"
pos = {"code": "600519.SH", "name": "测试", "otype": "breakout",
       "entry_price": 100.0, "entry_date": "2026-01-05"}
r_atr = TPC.check_position(dict(pos), use_atr=True)
r_off = TPC.check_position(dict(pos), use_atr=False)
check("B1 check_position(use_atr=True) 带 ATR；默认不带",
      "atr" in r_atr and any(s["type"] == "atr_stop_loss" for s in r_atr["atr"])
      and "atr" not in r_off, {"atr": r_atr.get("atr"), "off_keys": list(r_off)})

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_atr_stops.py" in rm)
_cfg = io.open(BASE / "config" / "params.yaml", encoding="utf-8").read()
check("B3 生产配置默认启用 ATR（risk.atr_stops.enabled: true）",
      "atr_stops:" in _cfg and "enabled: true" in _cfg.split("atr_stops:")[1][:120])

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

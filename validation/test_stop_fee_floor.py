# -*- coding: utf-8 -*-
r"""validation/test_stop_fee_floor.py — ★2026-11-27 P0-2：移动止盈的「费后保本」门槛

为什么有这一组
--------------
`risk/take_profit_check.py` 规则②原来是「从高点回撤 ≥ X% 且 ret > 0 ⇒ 落袋」；
但 A 股双边费用（佣金+印花税+过户费+滑点，R397 已按日分段）下，**+0.2% 的"盈利"费后是亏的**。
QuantDinger 的 `trailing_exit_locks_net_profit` 正是这条判据（`min_move = 2×fee + buffer`）。
本组守：① 费后保本线公式；② 费率归一；③ 端到端：+0.2% 不报移动止盈、+1.5% 必须报。

断言
----
  A1 `net_profit_floor` == `round_trip_cost` + buffer
  A2 `locks_net_profit`：+1% 为真、+0.1% 为假；空头对称
  A3 `coerce_rate`：0.1 → 0.001（百分数误传）、0.001 原样、负数 → 0
  A4 端到端（monkeypatch 行情）：ret=+0.2% 且回撤≥阈值 ⇒ **不得**出 pullback；+1.5% ⇒ 必须出
  B1 接线：take_profit_check 引用 net_profit_floor，规则②用 `ret >= _fee_floor`
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_stop_fee_floor.py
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


print("== 2026-11-27 移动止盈费后保本组 ==")
from data import fee_schedule as F                              # noqa: E402
import risk.take_profit_check as TPC                           # noqa: E402

d = "2026-11-27"
floor = F.net_profit_floor(d)
check("A1 费后保本线 = 往返成本（buffer=0）", abs(floor - F.round_trip_cost(d, "MIX")) < 1e-12,
      "floor=%.6f" % floor)
check("A2 locks_net_profit：+1% 真 / +0.1% 假 / 空头对称",
      F.locks_net_profit(10.0, 10.10, d) is True
      and F.locks_net_profit(10.0, 10.01, d) is False
      and F.locks_net_profit(10.0, 9.90, d, side="short") is True)
check("A3 coerce_rate：0.1→0.001 / 0.001→0.001 / -1→0",
      abs(F.coerce_rate(0.1) - 0.001) < 1e-12
      and abs(F.coerce_rate(0.001) - 0.001) < 1e-12
      and F.coerce_rate(-1) == 0.0)

# ---- 端到端：monkeypatch 行情，直接调 check_position ----
_FAKE = {}
def _fake_bars(code, n=120):
    return _FAKE["df"].copy()

TPC._latest_bars = _fake_bars
TPC._lookup_otype = lambda code: {}
TPC._stock_name = lambda code: "测试股"

dates = pd.bdate_range("2026-11-20", periods=6).strftime("%Y-%m-%d").tolist()
pos = {"code": "600519.SH", "name": "测试股", "otype": "breakout",
       "entry_price": 10.0, "entry_date": dates[0]}

def _run(close, high):
    _FAKE["df"] = pd.DataFrame({"date": dates, "open": [10.0] * 6,
                                "high": [10.0, 10.0, 10.0, high, high, high],
                                "low": [10.0] * 6, "close": [10.0] * 5 + [close]})
    return TPC.check_position(dict(pos))

_low = _run(10.02, 10.85)      # +0.2% < 费后保本线（~0.30%）；回撤 7.6% ≥ 6%
_high = _run(10.16, 10.85)     # +1.6% > 保本线；回撤 6.4% ≥ 6%
_types_low = [s["type"] for s in _low["signals"]]
_types_high = [s["type"] for s in _high["signals"]]
check("A4a ret=+0.2% 且回撤≥6% ⇒ 不得出 pullback（费后不赚）",
      "pullback" not in _types_low, _types_low)
check("A4b ret=+1.6% ⇒ 必须出 pullback", "pullback" in _types_high, _types_high)

src = io.open(BASE / "risk" / "take_profit_check.py", encoding="utf-8").read()
check("B1 接线：net_profit_floor + ret >= _fee_floor",
      "from data.fee_schedule import net_profit_floor" in src and "ret >= _fee_floor" in src)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_stop_fee_floor.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

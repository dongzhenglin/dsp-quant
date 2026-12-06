# -*- coding: utf-8 -*-
r"""validation/test_order_rules.py — ★2026-11-28 P0-2：订单级事前风控（vnpy_riskmanager 五条）

断言
----
  A1 validity：代码格式 / 买入 100 股整数倍（卖出允许零股）/ 标的存在
  A2 price：0.01 整数倍 / 涨跌停（prev_close ±10%）
  A3 size：单笔数量、单笔金额上限
  A4 active/daily：活动委托、当日委托/撤单笔数
  A5 duplicate：同 code+side+price 在窗口内重复
  A6 全合法 ⇒ ok；计数器跨日重置
  B1 接线：PaperAccount(risk_cfg=...) 拒单（max_order_qty）+ 计数落库；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_order_rules.py
"""
import io
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 订单级风控组 ==")
from risk import order_rules as R                               # noqa: E402

cfg = {"max_active": 2, "max_daily_orders": 3, "max_daily_cancels": 2,
       "max_order_qty": 1000, "max_order_value": 5000, "dup_window_sec": 10}
ok1, r1 = R.check_order("600519.SH", "buy", 10.0, 100, cfg=cfg)
check("A1 合法订单 ⇒ ok", ok1 and r1 == [], r1)
check("A1b 代码非法 / 买入 150 股 ⇒ 拒",
      not R.check_order("60051.SH", "buy", 10.0, 100, cfg=cfg)[0]
      and not R.check_order("600519.SH", "buy", 10.0, 150, cfg=cfg)[0])
check("A1c 卖出零股允许", R.check_order("600519.SH", "sell", 10.0, 150, cfg=cfg)[0])

check("A2 价格 10.005 / 涨跌停外 ⇒ 拒",
      not R.check_order("600519.SH", "buy", 10.005, 100, cfg=cfg)[0]
      and not R.check_order("600519.SH", "buy", 12.0, 100, prev_close=10.0, cfg=cfg)[0]
      and R.check_order("600519.SH", "buy", 10.9, 100, prev_close=10.0, cfg=cfg)[0])

check("A3 单笔数量/金额上限 ⇒ 拒",
      not R.check_order("600519.SH", "buy", 10.0, 1100, cfg=cfg)[0]
      and not R.check_order("600519.SH", "buy", 10.0, 600, cfg=cfg)[0])

check("A4 活动委托/当日委托/撤单上限 ⇒ 拒",
      not R.check_order("600519.SH", "buy", 10.0, 100, active_count=2, cfg=cfg)[0]
      and not R.check_order("600519.SH", "buy", 10.0, 100, daily_orders=3, cfg=cfg)[0]
      and not R.check_order("600519.SH", "buy", 10.0, 100, daily_cancels=2, cfg=cfg)[0])

now = 1000.0
check("A5 同价同向重复 ⇒ 拒；超窗 ⇒ ok",
      not R.check_order("600519.SH", "buy", 10.0, 100, cfg=cfg,
                        recent_orders=[("600519.SH", "buy", 10.0, now - 3)], now=now)[0]
      and R.check_order("600519.SH", "buy", 10.0, 100, cfg=cfg,
                        recent_orders=[("600519.SH", "buy", 10.0, now - 30)], now=now)[0])

# 计数器
import sqlite3                                                    # noqa: E402
con = sqlite3.connect(":memory:")
R.counters_init(con)
R.counters_bump(con, "demo", "2026-11-28")
R.counters_bump(con, "demo", "2026-11-28")
R.counters_bump(con, "demo", "2026-11-29")
check("A6 计数器累计 + 跨日重置",
      R.counters_get(con, "demo", "2026-11-28") == (2, 0)
      and R.counters_get(con, "demo", "2026-11-29") == (1, 0))

# 接线：PaperAccount 带 risk_cfg
from strategy.paper_account import PaperAccount                   # noqa: E402
acc = PaperAccount("t", cash=1_000_000, db_path=Path(tempfile.mkdtemp(prefix="pa_")) / "p.db",
                   risk_cfg={"max_order_qty": 100, "max_daily_orders": 5})
bad = acc.buy("600519.SH", 200, "2026-11-28", 10.0)
good = acc.buy("600519.SH", 100, "2026-11-28", 10.0)
c = acc._conn()
od, _ = R.counters_get(c, "t", "2026-11-28")
c.close()
check("B1 PaperAccount(risk_cfg) 拒单 + 计数落库",
      bad.get("ok") is False and "rejected" in bad and good.get("ok") is True and od == 1,
      {"bad": bad.get("rejected"), "good": good.get("ok"), "orders": od})

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_order_rules.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

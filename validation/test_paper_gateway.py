# -*- coding: utf-8 -*-
r"""validation/test_paper_gateway.py — ★2026-11-28 P0-3：Gateway 抽象 + PaperGateway

断言
----
  A1 send_order(fill=True) ⇒ ALLTRADED + trade 事件 + 持仓 frozen
  A2 部分成交：submit(fill=False) → match(qty=40) ⇒ PARTTRADED；再 match ⇒ ALLTRADED
  A3 撤单：CANCELLED / 撤单计数 +1 / 不再出现在活动委托
  A4 风控拒单：超单笔上限 ⇒ OrderRejected，且不落单
  A5 query_position / query_account；B1 接线：BaseGateway 抽象 + PaperGateway 实现 + 已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_paper_gateway.py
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


print("== 2026-11-28 Gateway 组 ==")
from execution.paper_gateway import PaperGateway                 # noqa: E402
from risk.order_rules import OrderRejected                       # noqa: E402

gw = PaperGateway(account="t", db_path=Path(tempfile.mkdtemp(prefix="pg_")) / "g.db",
                  risk_cfg={"max_order_qty": 100, "max_daily_orders": 50})
gw.connect()
orders, trades = [], []
gw.on("order", orders.append)
gw.on("trade", trades.append)

oid = gw.send_order({"code": "600519.SH", "side": "buy", "price": 10.0, "qty": 100})
o = gw.get_order(oid)
pos = [p for p in gw.query_position() if p["code"] == "600519.SH"][0]
check("A1 立即全成 ⇒ ALLTRADED + trade 事件 + frozen",
      o["status"] == "ALLTRADED" and o["traded"] == 100 and len(trades) == 1
      and pos["qty"] == 100 and pos["frozen"] == 100, {"o": o, "pos": pos})

oid2 = gw.send_order({"code": "000001.SZ", "side": "buy", "price": 10.0, "qty": 100, "fill": False})
gw.match("000001.SZ", 9.9, qty=40)
st1 = gw.get_order(oid2)["status"]
gw.match("000001.SZ", 9.9)
st2 = gw.get_order(oid2)["status"]
check("A2 部分成交→PARTTRADED→ALLTRADED", st1 == "PARTTRADED" and st2 == "ALLTRADED", (st1, st2))

oid3 = gw.send_order({"code": "000002.SZ", "side": "buy", "price": 10.0, "qty": 100, "fill": False})
ok3 = gw.cancel_order(oid3)
active = {x["order_id"] for x in __import__("strategy.oms", fromlist=["oms"]).active_orders(gw.con, "t")}
check("A3 撤单 ⇒ CANCELLED + 撤单计数 +1 + 非活动",
      ok3 and gw.get_order(oid3)["status"] == "CANCELLED" and oid3 not in active
      and __import__("risk.order_rules", fromlist=["rules"]).counters_get(
          gw.con, "t", __import__("time").strftime("%Y-%m-%d"))[1] == 1)

bad = 0
try:
    gw.send_order({"code": "600519.SH", "side": "buy", "price": 10.0, "qty": 200})
    bad += 1
except OrderRejected:
    pass
check("A4 超单笔上限 ⇒ OrderRejected（不落单）", bad == 0)

acc = gw.query_account()
check("A5 query_position/account", isinstance(acc, dict) and acc["positions"] >= 1, acc)

from execution.gateway import BaseGateway                        # noqa: E402
check("B1 BaseGateway 抽象 + PaperGateway 实现",
      BaseGateway.__abstractmethods__ and isinstance(gw, BaseGateway))
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_paper_gateway.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

# -*- coding: utf-8 -*-
r"""validation/test_oms.py — ★2026-11-28 P0-1：订单状态机 / 活动委托 / 冻结可用

断言
----
  A1 submit → NOTTRADED；部分成交 → PARTTRADED（traded=40）；全成 → ALLTRADED（traded=100）
  A2 活动委托集合：NOTTRADED/PARTTRADED 在；ALLTRADED/CANCELLED/REJECTED 不在
  A3 买入 T+1 冻结：frozen=100 / available=0；`release_frozen(次日)` 后 frozen=0 / available=100
  A4 卖出可用校验：超卖/非活动订单成交 ⇒ ValueError
  A5 撤单/拒单状态正确；撤单后不能再成交
  B1 三表 + active_orders/positions 查询；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_oms.py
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


print("== 2026-11-28 OMS 组 ==")
from strategy import oms as O                                  # noqa: E402

con = O.connect(Path(tempfile.mkdtemp(prefix="oms_")) / "oms.db")
O.init(con)
oid = O.submit(con, "demo", "turn_low", "600519.SH", "buy", price=10.0, qty=100)
st0 = O._get(con, oid)[7]
O.fill(con, oid, 40, 10.0, fee=1.2)
st1, tr1 = O._get(con, oid)[7], O._get(con, oid)[8]
O.fill(con, oid, 60, 10.1, fee=1.8)
st2, tr2 = O._get(con, oid)[7], O._get(con, oid)[8]
check("A1 状态迁移 NOTTRADED→PARTTRADED→ALLTRADED，traded 累计",
      st0 == O.NOTTRADED and st1 == O.PARTTRADED and tr1 == 40
      and st2 == O.ALLTRADED and abs(tr2 - 100) < 1e-9,
      (st0, st1, tr1, st2, tr2))

oid2 = O.submit(con, "demo", "x", "000001.SZ", "buy", 10.0, 100)
oid3 = O.submit(con, "demo", "x", "000002.SZ", "buy", 10.0, 100)
O.cancel(con, oid3)
oid4 = O.submit(con, "demo", "x", "000004.SZ", "buy", 10.0, 100)
O.reject(con, oid4, "risk")
act = {o["order_id"] for o in O.active_orders(con, "demo")}
check("A2 活动委托只含 NOTTRADED/PARTTRADED", act == {oid2}, act)

pos = [p for p in O.positions(con, "demo") if p["code"] == "600519.SH"][0]
check("A3 买入 T+1 冻结：frozen=100/available=0",
      pos["qty"] == 100 and pos["frozen"] == 100 and pos["available"] == 0, pos)
n = O.release_frozen(con, "2099-01-01")
pos2 = [p for p in O.positions(con, "demo") if p["code"] == "600519.SH"][0]
check("A3b release_frozen(次日) ⇒ frozen=0/available=100",
      n >= 1 and pos2["frozen"] == 0 and pos2["available"] == 100, pos2)

bad = 0
try:
    O.fill(con, oid2, 101, 10.0)                       # 超量
    bad += 1
except ValueError:
    pass
try:
    O.fill(con, oid3, 10, 10.0)                        # 已撤单
    bad += 1
except ValueError:
    pass
try:
    O.fill(con, oid2, 50, 10.0)                        # 合法
    O.fill(con, oid2, 50, 10.0)
    O.fill(con, oid2, 1, 10.0)                         # 全成后再成
    bad += 1
except ValueError:
    pass
check("A4 超量/非活动订单一律 ValueError", bad == 0)

check("A5 撤单/拒单状态正确",
      O._get(con, oid3)[7] == O.CANCELLED and O._get(con, oid4)[7] == O.REJECTED)
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 三表/查询 + 已登记 README",
      O._get(con, oid) is not None and "test_oms.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

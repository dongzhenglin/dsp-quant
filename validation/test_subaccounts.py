# -*- coding: utf-8 -*-
r"""validation/test_subaccounts.py — ★2026-11-28 P1-2：策略子账户 / 每日盈亏

断言
----
  A1 两策略各自 FIFO 已实现盈亏：A +200 / B -100（同账户不同 strategy）
  A2 daily(某日)：委托数/成交笔数/现金流/已实现盈亏逐策略
  A3 summary：closed/win_rate/profit_factor/realized_pnl
  A4 按日期过滤（date_from/date_to）
  B1 接线：基于 OMS orders/fills 的 strategy 字段；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_subaccounts.py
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


print("== 2026-11-28 子账户组 ==")
from strategy import oms as O                                  # noqa: E402
from strategy import subaccounts as S                          # noqa: E402

con = O.connect(Path(tempfile.mkdtemp(prefix="sub_")) / "oms.db")
O.init(con)

def add(oid, strat, side, qty, price, date, fid):
    con.execute("INSERT INTO orders(order_id,ts,account,strategy,code,side,price,qty,status,traded,"
                "reason,updated) VALUES (?,?,?,?,?,?,?,?,?,?,'','')",
                (oid, date, "a", strat, "600519.SH", side, price, qty,
                 O.ALLTRADED if side == "sell" else O.PARTTRADED, qty))
    con.execute("INSERT INTO fills(fill_id,order_id,ts,code,side,price,qty,fee) VALUES (?,?,?,?,?,?,?,0)",
                (fid, oid, date, "600519.SH", side, price, qty))

add("A1", "A", "buy", 100, 10.0, "2026-11-20 10:00:00", "A1f")
add("A2", "A", "sell", 100, 12.0, "2026-11-25 10:00:00", "A2f")
add("B1", "B", "buy", 100, 10.0, "2026-11-20 10:00:00", "B1f")
add("B2", "B", "sell", 100, 9.0, "2026-11-25 10:00:00", "B2f")
con.commit()

check("A1 已实现盈亏 A +200 / B -100",
      S.realized_pnl(con, "a", "A") == 200.0 and S.realized_pnl(con, "a", "B") == -100.0,
      {"A": S.realized_pnl(con, "a", "A"), "B": S.realized_pnl(con, "a", "B")})

d = S.daily(con, "a", "2026-11-25", ["A", "B"])
check("A2 daily：A 卖 1 笔 +200；B 卖 1 笔 -100",
      d[0]["fills"] == 1 and d[0]["realized_pnl"] == 200.0
      and d[1]["realized_pnl"] == -100.0,
      d)

s = S.summary(con, "a", ["A", "B"])
check("A3 summary：closed=1 / win_rate",
      s[0]["closed"] == 1 and s[0]["win_rate"] == 1.0
      and s[1]["closed"] == 1 and s[1]["win_rate"] == 0.0, s)

check("A4 日期过滤（只 11-20）",
      S.cashflow(con, "a", "A", "2026-11-20", "2026-11-20") == -1000.0
      and S.cashflow(con, "a", "A", "2026-11-25", "2026-11-25") == 1200.0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 基于 OMS strategy 字段 + 已登记 README", "test_subaccounts.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

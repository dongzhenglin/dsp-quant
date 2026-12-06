# -*- coding: utf-8 -*-
r"""validation/test_order_ledger.py — ★2026-11-27 P1-3：订单意图→成交→对账

断言
----
  A1 intent → 部分成交（partial）→ 全部成交（filled），状态与累计数量正确
  A2 账实一致 ⇒ reconcile ok
  A3 成交多于持仓 ⇒ position_missing；持仓多于成交 ⇒ position_ghost
  A4 非法 qty（<=0）⇒ ValueError；不存在的 intent 记成交 ⇒ KeyError
  A5 `pending()` 只列 open/partial（filled 不出现）
  B1 接线：三表 DDL 存在、reconcile 写 reconcile_runs；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_order_ledger.py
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


print("== 2026-11-27 订单账本组 ==")
from strategy import order_ledger as L                          # noqa: E402

db = Path(tempfile.mkdtemp(prefix="ol_")) / "ledger.db"
con = L.connect(db)
L.init(con)
iid = L.new_intent(con, "turn_low", "600519.SH", "buy", 100)
L.record_fill(con, iid, 40, 10.0, fee=1.2)
s1 = con.execute("SELECT status FROM order_intents WHERE id=?", (iid,)).fetchone()[0]
L.record_fill(con, iid, 60, 10.1, fee=1.8)
s2 = con.execute("SELECT status FROM order_intents WHERE id=?", (iid,)).fetchone()[0]
check("A1 部分成交→partial / 全部→filled",
      s1 == "partial" and s2 == "filled" and L.filled_qty(con, iid) == 100, (s1, s2))

r_ok = L.reconcile(con, {"600519.SH": 100})
check("A2 账实一致 ⇒ ok", r_ok["ok"] is True and r_ok["issues"] == [])

r_miss = L.reconcile(con, {"600519.SH": 80})
r_ghost = L.reconcile(con, {"600519.SH": 120})
check("A3 成交>持仓 ⇒ position_missing；持仓>成交 ⇒ position_ghost",
      r_miss["issues"][0]["reason"] == "position_missing"
      and r_ghost["issues"][0]["reason"] == "position_ghost",
      {"miss": r_miss["issues"], "ghost": r_ghost["issues"]})

bad = 0
try:
    L.new_intent(con, "x", "600519.SH", "buy", 0)
    bad += 1
except ValueError:
    pass
try:
    L.record_fill(con, "OI_not_exist", 1, 10.0)
    bad += 1
except KeyError:
    pass
check("A4 非法 qty/不存在 intent ⇒ 明确报错", bad == 0)

iid2 = L.new_intent(con, "x", "000001.SZ", "buy", 10)
pend = L.pending(con)
check("A5 pending 只列 open/partial",
      [p["id"] for p in pend] == [iid2], pend)

ddl = L.DDL
check("B1 三表 + reconcile 落库",
      all(t in ddl for t in ("order_intents", "fills", "reconcile_runs"))
      and con.execute("SELECT COUNT(*) FROM reconcile_runs").fetchone()[0] >= 3)
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_order_ledger.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

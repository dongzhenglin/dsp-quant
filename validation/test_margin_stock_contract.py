# -*- coding: utf-8 -*-
r"""validation/test_margin_stock_contract.py — ★R695：`margin_stock` 四列缺陷**不许复发**

背景（2026-10-02 修、2026-11-27 复核）
--------------------------------------
`rzrq_stock.db::margin_stock` 的 4 列曾被上游映射写错（2016+ 既有行）：

| 列 | 曾经装的是 | 正确语义 |
|---|---|---|
| `finance_repay` | `RQMCL`(融券卖出量)×10000 | **RZCHE 融资偿还额（元）** |
| `slo_sell_amount` | `RZCHE`(融资偿还额) | **RQMCL 融券卖出量（股）** |
| `slo_repay` | `RQCHL`×10000 | **RQCHL 融券偿还量（股）** |
| `slo_net` | `RQJMG`×10000 | **RQJMG 融券净增（股）** |

2026-10-02 已由 `data/fix_margin_stock_columns.py` 就地修复（备份表 `margin_stock_fix4_bak`），
`data/backfill_margin_stock.py` 新写入的也已是**正确映射的 8 列**。
2026-11-27 复核（本组守的就是这个结论）：

```
2010-2015  行=648,149  ｜ 4 列 NULL = 0
2016+      行=6,395,249｜ 4 列 NULL = 0
融资恒等式 |finance_net − (finance_buy − finance_repay)| > 1 万 ⇒ 0 行
融券恒等式 |slo_net − (slo_sell_amount − slo_repay)| > 0.5  ⇒ 0 行（**精确成立**）
样例 601318@2026-11-26：buy 192,497,318 − repay 300,235,482 = −107,738,164 ＝ finance_net ✓
                        sell 114,500 − repay 131,500 = −17,000 ＝ slo_net ✓
```

判据：
  A1 反证：恒等式检查器（纯函数）能同时识别"正确"与"列义互换"（把 ×10000 的旧缺陷判出来）
  B1 4 列**无 NULL**（分段都查：2010-2015 / 2016+）
  B2 **融资恒等式**违约行数 ≤ 登记上界（0）
  B3 **融券恒等式**违约行数 ≤ 登记上界（0，精确成立）
  B4 `MAX(date)` 不落后超过登记天数（日更接入后应为 10 天内 —— 与 `test_contract_freshness` 同尺但更快）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_margin_stock_contract.py
"""
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "rzrq_stock.db"
CUT = "2016-01-04"
MAX_ROWS = 0            # 恒等式违约登记上界（实测 0）
MAX_STALE_DAYS = 10     # 与 test_contract_freshness::ALLOW 同尺
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def finance_identity_bad(buy, repay, net):
    """纯函数：True = 违反 `net ≈ buy − repay`（容差 1 万元，覆盖四舍五入）。"""
    if buy is None or repay is None or net is None:
        return False
    return abs(net - (buy - repay)) > 10000


def slo_identity_bad(sell, repay, net):
    """纯函数：True = 违反 `net ≈ sell − repay`（容差 0.5 股）。"""
    if sell is None or repay is None or net is None:
        return False
    return abs(net - (sell - repay)) > 0.5


print("== R695 组：margin_stock 四列口径 ==")
print("-- A 反证 --")
check("A1 ★反证：恒等式检查器能识别正确行，也能抓出「列义互换」的旧缺陷",
      finance_identity_bad(192497318.0, 300235482.0, -107738164.0) is False
      and slo_identity_bad(114500.0, 131500.0, -17000.0) is False
      # 旧缺陷：finance_repay 里装的是 RQMCL×10000、slo_sell_amount 里装的是 RZCHE
      and finance_identity_bad(192497318.0, 114500.0 * 10000, -107738164.0) is True
      and slo_identity_bad(300235482.0, 131500.0 * 10000, -17000.0) is True)

print("-- B 实测 --")
if not DB.exists():
    print("  [SKIP] rzrq_stock.db 不存在")
else:
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=120)
    try:
        for lo, hi, lab in (("2010-01-01", "2015-12-31", "2010-2015"), (CUT, "2099-12-31", "2016+")):
            n, n1, n2, n3, n4 = con.execute(
                "select count(*), sum(finance_repay is null), sum(slo_sell_amount is null), "
                "sum(slo_repay is null), sum(slo_net is null) from margin_stock "
                "where date>=? and date<=?", (lo, hi)).fetchone()
            check("B1 [%s] 4 列无 NULL（行=%d）" % (lab, n),
                  n > 0 and (n1 or 0) == 0 and (n2 or 0) == 0 and (n3 or 0) == 0 and (n4 or 0) == 0,
                  "NULL 计数=%s/%s/%s/%s" % (n1, n2, n3, n4))

        bad_f = bad_s = 0
        cmp_f = cmp_s = 0
        for buy, repay, net, sell, srepay, snet in con.execute(
                "select finance_buy, finance_repay, finance_net, slo_sell_amount, slo_repay, slo_net "
                "from margin_stock where date>=? and finance_net is not null "
                "and slo_net is not null", (CUT,)):
            if buy is not None and repay is not None:
                cmp_f += 1
                if finance_identity_bad(buy, repay, net):
                    bad_f += 1
            if sell is not None and srepay is not None:
                cmp_s += 1
                if slo_identity_bad(sell, srepay, snet):
                    bad_s += 1
        check("B2 融资恒等式违约 ≤ %d（可比 %d 行）" % (MAX_ROWS, cmp_f), bad_f <= MAX_ROWS,
              "违约 %d 行%s" % (bad_f, ("（%.2f%%）" % (bad_f * 100.0 / cmp_f)) if cmp_f else ""))
        check("B3 融券恒等式违约 ≤ %d（可比 %d 行）" % (MAX_ROWS, cmp_s), bad_s <= MAX_ROWS,
              "违约 %d 行%s" % (bad_s, ("（%.2f%%）" % (bad_s * 100.0 / cmp_s)) if cmp_s else ""))

        mx = con.execute("select max(date) from margin_stock").fetchone()[0]
        try:
            lag = (date.today() - datetime.strptime(mx, "%Y-%m-%d").date()).days
        except (TypeError, ValueError):
            lag = None
        check("B4 MAX(date)=%s 落后 ≤ %d 天（日更已接）" % (mx, MAX_STALE_DAYS),
              lag is not None and lag <= MAX_STALE_DAYS, "落后 %s 天" % lag)
    except sqlite3.Error as e:
        check("B1-B4 可查询", False, str(e)[:80])
    finally:
        con.close()

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)

# -*- coding: utf-8 -*-
"""修复 rzrq_stock.db::margin_stock 2016+ 的 4 列缺陷（★2026-10-02，Lead 执行）。

缺陷（独立调查实测，证据见 docs/数据说明.md 将追加的章节）：
  · finance_repay   实际装的是 RQMCL(融券卖出量)，且被 ×10000
  · slo_sell_amount 实际装的是 RZCHE(融资偿还额)（列义与列名互换）
  · slo_repay       实际装的是 RQCHL(融券偿还量)，×10000
  · slo_net         实际装的是 RQJMG(融券净增)，×10000
修复（就地换算，无网络）：finance_repay ← slo_sell_amount(RZCHE)；
  slo_sell_amount ← finance_repay/1e4(RQMCL)；slo_repay ← slo_repay/1e4；slo_net ← slo_net/1e4。
  依据：三个股数列的**每个非零值都是 10000 的精确整数倍**（100.00%），÷10000 无损。

本脚本：① 备份 4 列（新表 margin_stock_fix4_bak）② 单事务 UPDATE ③ 打印修复前后验收判据。
回滚：见 docs（或 UPDATE ... SET finance_repay=slo_sell_amount*1e4, slo_sell_amount=finance_repay, ...）。
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# ★R45：跟随仓根（原为硬编码 D:\DEEPSEEK\DSHQuant\... —— 主系统搬家后指向桩目录）
DB = Path(__file__).resolve().parent.parent / "data" / "cache" / "rzrq_stock.db"
CUT = "2016-01-04"


def ro(p: Path):
    """只读连接：★不要用 immutable=1（对正在写入的库会 torn read 报 malformed）。"""
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=120)


def criteria(con) -> dict:
    q = lambda s: con.execute(s).fetchone()[0]          # noqa: E731
    total = q("SELECT COUNT(*) FROM margin_stock WHERE date>=?") if False else \
        con.execute("SELECT COUNT(*) FROM margin_stock WHERE date>=?", (CUT,)).fetchone()[0]
    viol_d = con.execute(
        "SELECT COUNT(*) FROM margin_stock WHERE date>=? AND slo_sell_amount IS NOT NULL "
        "AND slo_repay IS NOT NULL AND slo_net IS NOT NULL "
        "AND ABS(slo_net-(slo_sell_amount-slo_repay))>0.5", (CUT,)).fetchone()[0]
    viol_f = con.execute(
        "SELECT COUNT(*) FROM margin_stock WHERE date>=? AND finance_net IS NOT NULL "
        "AND finance_buy IS NOT NULL AND finance_repay IS NOT NULL "
        "AND ABS(finance_net-(finance_buy-finance_repay))<=10000", (CUT,)).fetchone()[0]
    nulls = con.execute(
        "SELECT COUNT(*) FROM margin_stock WHERE date>=? AND (finance_repay IS NULL OR "
        "slo_sell_amount IS NULL OR slo_repay IS NULL OR slo_net IS NULL)", (CUT,)).fetchone()[0]
    anchor = con.execute("SELECT SUM(finance_balance) FROM margin_stock WHERE date='2026-09-07'"
                         ).fetchone()[0]
    return {"rows_2016plus": total, "slo_invariant_violations": viol_d,
            "slo_violation_pct": round(viol_d * 100.0 / max(1, total), 2),
            "finance_identity_ok": viol_f,
            "finance_identity_pct": round(viol_f * 100.0 / max(1, total), 2),
            "rows_with_null_in_4": nulls, "sum_finance_balance_20260907": anchor}


def main() -> int:
    apply = "--apply" in sys.argv
    con = sqlite3.connect(str(DB), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    try:
        before = criteria(con)
        print("[修复前] %s" % before)
        if not apply:
            print("（演练：未做任何修改。确认后加 --apply）")
            return 0

        # ① 备份（幂等：已存在就跳过，避免覆盖原始值）
        has = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                          "AND name='margin_stock_fix4_bak'").fetchone()[0]
        if not has:
            con.execute("CREATE TABLE margin_stock_fix4_bak AS SELECT code,date,finance_repay,"
                        "slo_sell_amount,slo_repay,slo_net FROM margin_stock WHERE date>=?", (CUT,))
            con.commit()
            n = con.execute("SELECT COUNT(*) FROM margin_stock_fix4_bak").fetchone()[0]
            print("[备份] margin_stock_fix4_bak = %d 行（存 4 列原始值，回滚用）" % n)
        else:
            print("[备份] 已存在 margin_stock_fix4_bak，跳过（保护原始备份）")

        # ② 单事务更新（SQL 的 SET 右值按旧行求值 → 一条语句即可完成"互换"）
        t0 = datetime.now()
        cur = con.execute(
            "UPDATE margin_stock SET "
            " finance_repay   = slo_sell_amount, "       # RZCHE 融资偿还额（元）
            " slo_sell_amount = finance_repay / 10000.0, "  # RQMCL 融券卖出量（股）
            " slo_repay       = slo_repay     / 10000.0, "  # RQCHL 融券偿还量（股）
            " slo_net         = slo_net       / 10000.0 "   # RQJMG 融券净增（股）
            "WHERE date >= ?", (CUT,))
        con.commit()
        print("[更新] rowcount=%s 用时 %.1fs" % (cur.rowcount, (datetime.now() - t0).total_seconds()))

        after = criteria(con)
        print("[修复后] %s" % after)
        print("\n[验收] 融券恒等式违约 %d → %d（占比 %.2f%% → %.2f%%）"
              % (before["slo_invariant_violations"], after["slo_invariant_violations"],
                 before["slo_violation_pct"], after["slo_violation_pct"]))
        print("[验收] 市场级锚点 SUM(finance_balance)@2026-09-07 未变：%s == %s → %s"
              % (before["sum_finance_balance_20260907"], after["sum_finance_balance_20260907"],
                 before["sum_finance_balance_20260907"] == after["sum_finance_balance_20260907"]))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())

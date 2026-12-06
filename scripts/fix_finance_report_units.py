# -*- coding: utf-8 -*-
r"""scripts/fix_finance_report_units.py — ★R672：修 `finance_report` 的历史**量纲级脏值**（1e8 倍）

根因（已在 `data/finance_calc.py::to_yi` 修掉，本脚本只修**存量**）
--------------------------------------------------------------
旧实现：`v/1e8 if abs(v) > 1e7 else v` —— 把 `[1e4, 1e7)` 区间的**元**当成"亿"。
样本：002776 的 2026-06-30 营业总收入原始值 `"990.64万"` ⇒ 9,906,400 元 ⇒ 未除 1e8
⇒ 入库成 **9,906,400 亿**。全表由此产生 56 行量纲级脏值（含负净利：000587 −2,310,900 亿）。

判据（为什么可以"就地除以 1e8"而不是重拉）
--------------------------------------------
`finance_report` 的金额列单位是**亿元**。任何 A 股的**营收/净利**都不可能有 `1e4 亿 = 1 万亿`
以上的量级（全 A 营收最大的中国石油约 3 万亿 = 30,000 亿）—— 所以
**`1e4 <= |v| < 1e7` 的行只可能是"元被当成了亿"**，除以 1e8 即恢复；
`|v| >= 1e7` 的行在旧逻辑里已经除过（不受影响），`|v| < 1e4` 的行本来就是亿。

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\fix_finance_report_units.py            # 预演（默认）
    .venv\Scripts\python.exe -B -X utf8 scripts\fix_finance_report_units.py --apply    # 落库
退出码：0 正常（含"无需修"）；1 参数/库错误。
★落库前把受影响行 dump 到 `_tmp/finance_unit_fix_<ts>.json`（可原路乘回 1e8）。
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "finance.db"
COLS = ("revenue", "net_profit", "sq_revenue", "sq_net_profit")
LO, HI = 1e4, 1e7          # [1e4, 1e7) 在"亿"单位下物理不可能
FACTOR = 1e8


def is_dirty(v):
    """纯函数：该金额是否是「元被当成亿」的脏值。"""
    if v is None:
        return False
    try:
        a = abs(float(v))
    except (TypeError, ValueError):
        return False
    return LO <= a < HI


def main() -> int:
    ap = argparse.ArgumentParser(description="修 finance_report 的历史量纲脏值（除以 1e8）")
    ap.add_argument("--apply", action="store_true", help="真写库（默认只预演）")
    a = ap.parse_args()
    if not DB.exists():
        print("!! 缺库：%s" % DB)
        return 1
    con = sqlite3.connect(str(DB), timeout=60)
    try:
        # 统计 + 取样
        hits = []
        for col in COLS:
            for row in con.execute(
                    "select code, period, %s from finance_report where %s is not null "
                    "and abs(%s) >= ? and abs(%s) < ?" % (col, col, col, col), (LO, HI)):
                hits.append((col, row[0], row[1], row[2]))
        if not hits:
            print("✓ 无需修：没有落在 [%g, %g) 的金额" % (LO, HI))
            return 0
        from collections import Counter
        c = Counter(h[0] for h in hits)
        print("命中 %d 行（%s）" % (len(hits), dict(c)))
        for h in hits[:8]:
            print("   %-14s %-8s %-12s %s → %s" % (h[0], h[1], h[2], h[3], h[3] / FACTOR))
        if not a.apply:
            print("（预演：加 --apply 落库；落库前会 dump 受影响行）")
            return 0
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dump = BASE / "_tmp" / ("finance_unit_fix_%s.json" % stamp)
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_text(json.dumps([{"col": x[0], "code": x[1], "period": x[2], "old": x[3]}
                                    for x in hits], ensure_ascii=False, indent=1), encoding="utf-8")
        n = 0
        for col in COLS:
            cur = con.execute(
                "update finance_report set %s = %s / ? where %s is not null "
                "and abs(%s) >= ? and abs(%s) < ?" % (col, col, col, col, col),
                (FACTOR, LO, HI))
            n += cur.rowcount
        con.commit()
        print("✓ 已修 %d 行（dump: %s）" % (n, dump.relative_to(BASE)))
        # 复核
        left = 0
        for col in COLS:
            left += con.execute(
                "select count(*) from finance_report where %s is not null "
                "and abs(%s) >= ? and abs(%s) < ?" % (col, col, col), (LO, HI)).fetchone()[0]
        print("复核：仍落在 [%g, %g) 的行数 = %d（应为 0）" % (LO, HI, left))
        return 0 if left == 0 else 2
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())

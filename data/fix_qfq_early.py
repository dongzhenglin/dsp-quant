# -*- coding: utf-8 -*-
r"""data/fix_qfq_early.py — ★R735：qfq 2000-2001 早期异常的**评审式**清理（不臆造价格）

## 评审结论（2026-12-02，33 行 qfq 超限）
| 类 | 行数 | 判据 | 处置 |
|---|---|---|---|
| A 首行无前收 | 25 | 该 code 的 qfq **第一行** ⇒ pct 无定义 | `preclose=NULL / pct_chg=NULL`（诚实留空） |
| B 有 raw 对照且 pct 一致 | 4 | `qfq_pct ≈ raw_pct`（±1pp）⇒ 真实除权/无涨跌停日 | 不动，登记 |
| C 有 raw 但因子不符 | 1 | 000058.SZ@2000-04-03：raw +11.09% vs qfq +27.5% | 不动（无可靠基准，不猜） |
| D 有前 qfq、无 raw | 3 | 000015/000613/000003：qfq 链 −21%~−24% | 不动，登记 |

★为什么不按 `adjustment_factors` 重建：实测 000058.SZ 因子表给 2000-04-03 k=0.6423（前收 22.48），
  而当日 raw 除权参考价 25.79（应有 k≈0.737）⇒ 因子与当期除权口径不一致，重建会**制造**新跳空（R737 事件表已收录该事件：k_formula=0.6423 / k_obs=0.7369 / verified=0）。
  故只清「无定义 pct」，其余登记为已知历史口径差异（策略窗口 2019+ 不含）。

## 用法
    python data/fix_qfq_early.py            # dry-run
    python data/fix_qfq_early.py --apply    # 清 25 行无定义 pct（备份 CSV）
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
try:
    from data.cache import CACHE_DIR
except Exception:                                            # pragma: no cover
    CACHE_DIR = BASE / "data" / "cache"
BARS = Path(CACHE_DIR) / "bars.db"
LOGS = BASE / "logs"

#: 评审后登记的历史口径差异（守卫豁免；每条必须写理由）
KNOWN = {
    "000058.SZ@2000-04-03": "qfq 因子 0.6423 与当日除权参考价 25.79（k≈0.737）不一致，无可靠基准不猜",
    "600833.SH@2000-06-23": "qfq 与 raw 均为 −26%（真实除权/无涨跌停日，与 raw 一致）",
    "600833.SH@2001-02-23": "qfq 与 raw 均为 −24%（真实除权日）",
    "000546.SZ@2001-09-28": "qfq 与 raw 均为 −32%（真实除权日）",
    "000546.SZ@2001-12-28": "qfq 与 raw 均为 −23%（真实除权日）",
    "000015.SZ@2001-02-09": "qfq 链 −23.1%，无 raw 对照",
    "000613.SZ@2001-10-19": "qfq 链 −21.1%，无 raw 对照",
    "000003.SZ@2001-12-21": "qfq 链 −23.9%，无 raw 对照",
}


def lim(code: str, date: str) -> float:
    b = code.split(".")[0]
    if b.startswith(("920", "8", "4")):
        return 30.0
    if b.startswith(("300", "301")) and date >= "2020-08-24":
        return 20.0
    if b.startswith(("688", "689")) and date >= "2019-07-22":
        return 20.0
    return 10.0


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 qfq 2000-2001 无定义 pct")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(str(BARS), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    cur = con.cursor()
    try:
        rows = cur.execute(
            "SELECT code,date,pct_chg,close,preclose FROM daily_bar WHERE adjust='qfq' "
            "AND date BETWEEN '2000-01-01' AND '2001-12-31' AND abs(pct_chg)>21 AND preclose>=0.05").fetchall()
        cands = [(c, d, p, cl, pre) for c, d, p, cl, pre in rows if abs(p) > lim(c, d) + 11]
        plan_null, plan_keep = [], []
        for c, d, p, cl, pre in cands:
            prev = cur.execute("SELECT close FROM daily_bar WHERE code=? AND adjust='qfq' AND date<? "
                               "ORDER BY date DESC LIMIT 1", (c, d)).fetchone()
            if prev is None:
                plan_null.append((c, d, p))
                continue
            rawn = cur.execute("SELECT close,pct_chg FROM daily_bar WHERE code=? AND date=? "
                               "AND adjust='none'", (c, d)).fetchone()
            note = "无raw对照"
            if rawn and rawn[1] is not None:
                rr = float(rawn[1])
                note = "raw_pct=%.2f" % rr
                if abs(rr - p) <= 1.0:
                    note += " 与qfq一致(真实事件)"
            key = f"{c}@{d}"
            plan_keep.append((c, d, p, note, key in KNOWN))

        print("候选 %d：清空无定义 pct %d / 保留 %d（其中已登记 %d）" % (
            len(cands), len(plan_null), len(plan_keep),
            sum(1 for x in plan_keep if x[4])))
        for x in plan_keep:
            print("  keep %-11s %-10s pct=%7.1f  %s%s" % (
                x[0], x[1], x[2], x[3], "  [已知]" if x[4] else "  ★未登记"))
        if not a.apply:
            print("dry-run：未写库（--apply 清 %d 行）" % len(plan_null))
            return 0
        if plan_null:
            LOGS.mkdir(parents=True, exist_ok=True)
            bak = LOGS / ("fix_qfq_early_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
            with open(bak, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["code", "date", "old_pct", "new_pct", "new_preclose"])
                for c, d, p in plan_null:
                    w.writerow([c, d, p, None, None])
            print("备份 →", bak)
            con.execute("BEGIN IMMEDIATE")
            n = 0
            for c, d, p in plan_null:
                cur.execute("UPDATE daily_bar SET preclose=NULL, pct_chg=NULL "
                            "WHERE code=? AND date=? AND adjust='qfq'", (c, d))
                n += cur.rowcount
            con.commit()
            print("已清空 %d 行无定义 pct" % n)
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""data/clean_weekend_bars.py — 清理 bars.db 里落在周末的无效行（★2026-11-25 R627）

背景（数据实证）
----------------
  risk/data_audit.py 的 B3「周末日期」检查：
      [FAIL] 周末日期: 161 行落在周末
  ⇒ 健康度被这条 FAIL 拉到 78/100，并**阻断策略/回测执行**。

  定位结果（只读查询）：
      · 总数 **161** 行
      · source 全部 = eltdx_raw_hist（R396 那次「通达信 raw 历史回补」）
      · adjust 全部 = none
      · 涉及 **18** 只代码，日期集中在 **1993-05-01（周六）/ 05-02（周日）**
  ⇒ 这些日期**根本不是交易日** ⇒ 是垃圾数据，**删除零损失**。

用法
----
    # 看会删哪些（默认，不写库）
    .venv/Scripts/python.exe -B -X utf8 data/clean_weekend_bars.py

    # 真的删
    ... --apply
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "bars.db"

#: 只允许清这个已知来源（避免误删别家数据）
ALLOWED_SOURCES = ("eltdx_raw_hist",)

WHERE = "strftime('%w', date) IN ('0','6') AND source = ?"


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 bars.db 中落在周末的无效行")
    ap.add_argument("--source", default="eltdx_raw_hist", help="只清该来源")
    ap.add_argument("--apply", action="store_true", help="真的删除（默认 dry-run）")
    a = ap.parse_args()

    if a.source not in ALLOWED_SOURCES:
        raise SystemExit("refuse: --source=%r not in %s" % (a.source, ALLOWED_SOURCES))

    con = sqlite3.connect(DB.as_posix(), timeout=60)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        n = con.execute("SELECT COUNT(*) FROM daily_bar WHERE " + WHERE, (a.source,)).fetchone()[0]
        print("[target] %s weekend rows = %d" % (a.source, n))
        if not n:
            print("[done] nothing to clean")
            return 0

        rows = con.execute(
            "SELECT code, date, adjust, COUNT(*) FROM daily_bar WHERE " + WHERE +
            " GROUP BY code, date, adjust ORDER BY date LIMIT 12", (a.source,)).fetchall()
        print("[sample] first %d groups:" % len(rows))
        for r in rows:
            print("   %-12s %s adjust=%-5s x%d" % (r[0], r[1], r[2], r[3]))

        print()
        if not a.apply:
            print("(dry-run; add --apply to delete)")
            return 0

        con.execute("BEGIN IMMEDIATE")
        cur = con.execute("DELETE FROM daily_bar WHERE " + WHERE, (a.source,))
        con.commit()
        print("[done] deleted %d rows" % cur.rowcount)
        left = con.execute("SELECT COUNT(*) FROM daily_bar WHERE " + WHERE, (a.source,)).fetchone()[0]
        print("[verify] remaining = %d (expect 0)" % left)
        return 0 if left == 0 else 1
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

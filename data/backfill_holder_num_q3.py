# -*- coding: utf-8 -*-
"""data/backfill_holder_num_q3.py — 把 gdhs 的 Q3(20260930) 股东户数补进 finance_ext（★2026-11-24 R554）

背景（数据实证）
----------------
  finance_ext.db::holder_num  最新季末 = **20260630（Q2）**，5,902 行；库 mtime 2026-10-04（冻结）
  gdhs_full.db::gdhs          最新季末 = **20260930（Q3）**，5,419 行；mtime 2026-11-23（新鲜）
  ⇒ 差距只有 **Q3 一期**。

本脚本 = 决策清单里的「方案 D（补数）」：**只 INSERT 一期，不动任何消费端代码**。

★限制（务必知道）
------------------
  gdhs 只有 13 列，而 holder_num 有 45 列（top10_* / institution_* / qfii_* 等）
  ⇒ 补进去的 Q3 行**只有户数相关列**，机构明细类列一律为 NULL。**不是完整补数**。

写法遵循仓库契约（data/data_contract.py）
-----------------------------------------
  ROW_KEY_COLUMNS["holder_num"] = ("code", "endDate", "m_timetag")
  row_key = sha1("|".join(code, endDate, m_timetag))，NULL/NaN 当空串
  PERIOD_SOURCE_CHAIN["holder_num"] = ("m_timetag", "endDate") ⇒ 两列**互斥**
  实测 Q2 行：m_timetag 非空 5,556 / endDate 非空 346 ⇒ 本脚本统一写 **m_timetag**、endDate 留 NULL

用法
----
    # 看会补多少（不写库，默认）
    .venv/Scripts/python.exe -B -X utf8 data/backfill_holder_num_q3.py

    # 真的写
    .venv/Scripts/python.exe -B -X utf8 data/backfill_holder_num_q3.py --apply

    # 换期别（默认 20260930）
    ... --period 20260630
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FIN = BASE / "data" / "cache" / "finance_ext.db"
GDHS = BASE / "data" / "cache" / "gdhs_full.db"


def norm_code(c: str) -> str:
    c = str(c).strip().upper()
    if "." in c:
        return c
    if len(c) != 6 or not c.isdigit():
        return c
    if c[0] in "69":
        return c + ".SH"
    if c[0] in "03":
        return c + ".SZ"
    if c[0] in "48":
        return c + ".BJ"
    return c


def load_gdhs(period: str):
    con = sqlite3.connect("file:" + GDHS.as_posix() + "?mode=ro", uri=True)
    try:
        return con.execute(
            "SELECT code, holder_num, ann_date FROM gdhs WHERE period=? AND holder_num IS NOT NULL",
            (period,)).fetchall()
    finally:
        con.close()


def existing(period: str):
    con = sqlite3.connect("file:" + FIN.as_posix() + "?mode=ro", uri=True)
    try:
        return {r[0] for r in con.execute("SELECT code FROM holder_num WHERE period=?", (period,))}
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="把 gdhs 指定期别的股东户数补进 finance_ext::holder_num")
    ap.add_argument("--period", default="20260930", help="期别 YYYYMMDD（默认 20260930 = Q3）")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认 dry-run）")
    a = ap.parse_args()

    sys.path.insert(0, str(BASE))
    from data.data_contract import row_key_of          # 契约唯一来源，不自己发明

    rows = load_gdhs(a.period)
    have = existing(a.period)
    print("[源] gdhs period=%s 有 %d 行（holder_num 非空）" % (a.period, len(rows)))
    print("[目标] finance_ext::holder_num period=%s 已有 %d 个代码" % (a.period, len(have)))

    plan = []
    skip_dup = 0
    for code, hnum, ann in rows:
        c = norm_code(code)
        if c in have:
            skip_dup += 1
            continue
        rk = row_key_of(c, None, a.period)              # endDate=NULL, m_timetag=period
        plan.append((c, a.period, a.period, float(hnum), ann, rk))

    print("[计划] 可插入 %d 行（跳过已存在 %d）" % (len(plan), skip_dup))
    for r in plan[:5]:
        print("   code=%s period=%s m_timetag=%s holder_num=%.0f ann_date=%s" % (r[0], r[1], r[2], r[3], r[4]))
    print("   ★注意：top10_*/institution_*/qfii_* 等列将为 NULL（gdhs 不提供）")

    if not a.apply:
        print("（dry-run；加 --apply 才会写库）")
        return 0
    if not plan:
        print("[完成] 无需插入")
        return 0

    con = sqlite3.connect(FIN.as_posix(), timeout=60)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        n = 0
        for c, period, mt, hnum, ann, rk in plan:
            con.execute(
                "INSERT OR IGNORE INTO holder_num (code, period, m_timetag, holder_num, ann_date, row_key) "
                "VALUES (?,?,?,?,?,?)", (c, period, mt, hnum, ann, rk))
            n += 1
        con.commit()
        print("[完成] 已插入 %d 行（period=%s）" % (n, a.period))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
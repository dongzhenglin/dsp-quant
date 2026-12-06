# -*- coding: utf-8 -*-
"""data/verify_finance_ts_write.py — `financials_ts` 写入的**前后对比校验器**（★2026-10-04 新增）

为什么需要它
============
`data/cache/finance_ts.db` 是**生产关键资产**（332,260 行 / 5,580 主体 / 1988-12-31 起，7+ 个消费方读它）。
本仓已经踩过"看起来成功但把数据改坏"的坑（见 AGENTS.md：`INSERT OR REPLACE` 会把本通道取不到的列
**静默抹成 NULL**）。所以任何一次批量写入都必须能与**写入前快照**逐行对拍，而不是只看总行数。

它检查三件事：
  ① **行数/主体数差**是否与本次预期的写入量一致；
  ② **关键列的 NULL 数量差**——NULL 变多**只允许等于新增行数**（新增行可能天然缺某些列），
     若超过，说明有**既有行被改坏**（这正是 `INSERT OR REPLACE` 的症状）；
  ③ **抽样逐行比对**——重叠键的取值必须**逐位相同**。

用法
----
    rem 先备份（在任何批量写入之前！）
    copy data\\cache\\finance_ts.db data\\cache\\finance_ts.db.bak-<日期>

    <venv>\\Scripts\\python.exe -X utf8 data\\verify_finance_ts_write.py ^
        --before data\\cache\\finance_ts.db.bak-20261004-emspider ^
        --after  data\\cache\\finance_ts.db

    rem 只看汇总（不抽样逐行）
    <venv>\\Scripts\\python.exe -X utf8 data\\verify_finance_ts_write.py --before <旧> --after <新> --limit 0

退出码：0 = 通过；1 = 发现既有行被改坏（NULL 超增或取值不同）。
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

#: 必须盯着看的列（NULL 变化是"列被抹空"的唯一可观测信号）
WATCH_COLS = ("ann_date", "total_revenue", "n_income", "total_hldr_eqy_exc_min_int",
              "total_share", "total_assets", "net_cash_operate", "ann_date_source",
              "available_at", "source_published_at", "observed_at", "revision_id")
TABLE = "financials_ts"


def _cols(con: sqlite3.Connection, table: str) -> list:
    return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]


def _con(p: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(p).as_posix()}?mode=ro", uri=True)


def stats(p: str, watch: list) -> dict:
    con = _con(p)
    n, codes = con.execute(f'SELECT COUNT(*), COUNT(DISTINCT code) FROM "{TABLE}"').fetchone()
    nulls = {c: con.execute(f'SELECT COUNT(*) FROM "{TABLE}" WHERE {c} IS NULL').fetchone()[0]
             for c in watch}
    con.close()
    return {"rows": n, "codes": codes, "nulls": nulls}


def sample(p: str, watch: list, limit: int) -> dict:
    if limit <= 0:
        return {}
    con = _con(p)
    out = {}
    for r in con.execute(f'SELECT code, end_date, {",".join(watch)} FROM "{TABLE}" '
                         f'ORDER BY code, end_date LIMIT ?', (limit,)):
        out[(r[0], r[1])] = tuple(r[2:])
    con.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="financials_ts 写入前后对比校验")
    ap.add_argument("--before", required=True, help="写入前备份库路径")
    ap.add_argument("--after", default=str(BASE / "data" / "cache" / "finance_ts.db"))
    ap.add_argument("--limit", type=int, default=3000, help="抽样逐行比对的键数（0=不比）")
    args = ap.parse_args()

    cb = _cols(_con(args.before), TABLE)
    ca = _cols(_con(args.after), TABLE)
    watch = [c for c in WATCH_COLS if c in ca and c in cb]
    print(f"目标表 : {TABLE}")
    print(f"列变化 : before {len(cb)} 列 → after {len(ca)} 列"
          + (f"；新增 {sorted(set(ca) - set(cb))}；缺失 {sorted(set(cb) - set(ca))}"
             if set(ca) != set(cb) else "（无变化）"))

    a, b = stats(args.before, watch), stats(args.after, watch)
    print(f"\n{'指标':26s} {'写入前':>12s} {'写入后':>12s}  差异")
    print("-" * 64)
    print(f"{'总行数':26s} {a['rows']:>12,} {b['rows']:>12,}  {b['rows'] - a['rows']:+d}")
    print(f"{'主体数':26s} {a['codes']:>12,} {b['codes']:>12,}  {b['codes'] - a['codes']:+d}")
    row_delta = b["rows"] - a["rows"]

    problems = []
    for c in watch:
        d = b["nulls"][c] - a["nulls"][c]
        note = ""
        if d > 0:
            note = "（新增行天然缺该列，允许）" if d <= row_delta else "  ← ★超过新增行数：既有行被抹空！"
            if d > row_delta:
                problems.append(f"{c}: NULL 增加 {d} > 新增行 {row_delta}")
        print(f"  {c:24s} NULL {a['nulls'][c]:>9,} → {b['nulls'][c]:>9,}  {d:+d} {note}")

    if args.limit > 0:
        sa, sb = sample(args.before, watch, args.limit), sample(args.after, watch, args.limit)
        same = diff = 0
        examples = []
        for k, v in sa.items():
            if k not in sb:
                continue
            if sb[k] == v:
                same += 1
            else:
                diff += 1
                if len(examples) < 5:
                    examples.append((k, v, sb[k]))
        print(f"\n抽样逐行比对（前 {args.limit} 键，重叠 {same + diff} 个）："
              f"相同 {same} / 不同 {diff}")
        for k, o, n in examples:
            print(f"   差异 {k}\n      旧: {o}\n      新: {n}")
        if diff:
            problems.append(f"抽样中有 {diff} 个重叠键取值不同")

    print("\n" + "=" * 64)
    if problems:
        print("结论：★不通过 —— 既有行被改动：")
        for p in problems:
            print("   -", p)
        return 1
    print("结论：通过 —— 只有预期的行数变化，无既有行被改坏。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

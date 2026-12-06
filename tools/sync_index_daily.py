# -*- coding: utf-8 -*-
"""tools/sync_index_daily.py — 用 bars.db 的指数日线补齐 `index_daily.db`（遗留表）。

## 背景

`index_daily.db::index_daily`（46 个指数、source='quant_data'）**没有任何抓取脚本在写**：
`data/fetch_index_daily.py` 走 `DailyCache.put_daily(adjust='none')`，写的是 **bars.db**。
于是这张表从 2026-09-08 起就再没更新过（实测 2026-11-28）。

本仓业务代码（ui/factors/report）**没有消费方**，只有 `data/audit_history_coverage.py` 与
`data/quality_gate.py` 在读——但它出现在覆盖审计里，会让"数据缺失"的结论失真。

## 做法

以 bars.db 为准（`adjust='none'`，指数代码形如 `SH.000001`），把 `index_daily` 里缺的日期补上：
代码映射 `000001.SH ↔ SH.000001`（后缀式 ↔ 前缀式），只 INSERT 缺失行，不覆盖既有值。

    <py> -B -X utf8 tools/sync_index_daily.py            # 预演
    <py> -B -X utf8 tools/sync_index_daily.py --apply
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX_DB = ROOT / "data" / "cache" / "index_daily.db"
BARS_DB = ROOT / "data" / "cache" / "bars.db"


def to_prefix(code: str) -> str:
    """000001.SH → SH.000001"""
    c = str(code).strip().upper()
    if "." in c:
        a, b = c.split(".", 1)
        return f"{b}.{a}" if len(b) == 2 else c
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    idx = sqlite3.connect(f"file:{INDEX_DB.as_posix()}?mode=ro" if not args.apply
                          else INDEX_DB.as_posix(), uri=True, timeout=60)
    idx.execute("ATTACH DATABASE ? AS b", (f"file:{BARS_DB.as_posix()}?mode=ro",))
    codes = [r[0] for r in idx.execute("SELECT DISTINCT code FROM index_daily")]
    total = 0
    for code in codes:
        pref = to_prefix(code)
        if not args.apply:
            n = idx.execute(
                "SELECT COUNT(*) FROM b.daily_bar b WHERE b.code=? AND b.adjust='none' "
                "AND b.date > (SELECT COALESCE(MAX(date),'1900-01-01') FROM index_daily WHERE code=?)",
                (pref, code)).fetchone()[0]
            total += n
            continue
        cur = idx.execute(
            "INSERT INTO index_daily (code, date, open, high, low, close, volume, amount, "
            "index_code, category, source) "
            "SELECT ?, b.date, b.open, b.high, b.low, b.close, b.volume, b.amount, ?, '宽基', 'bars_sync' "
            "FROM b.daily_bar b WHERE b.code=? AND b.adjust='none' "
            "AND b.date > (SELECT COALESCE(MAX(date),'1900-01-01') FROM index_daily WHERE code=?) "
            "AND NOT EXISTS (SELECT 1 FROM index_daily i WHERE i.code=? AND i.date=b.date)",
            (code, code, pref, code, code))
        total += cur.rowcount
        idx.commit()
    if args.apply:
        idx.commit()
    mx = idx.execute("SELECT MAX(date), COUNT(*) FROM index_daily").fetchone()
    print(f"{'写入' if args.apply else '可补'} {total} 行 | 表内 {mx[1]:,} 行 | 最新 {mx[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""data/normalize_margin_dates.py  两融库日期格式归一 + 去重（YYYYMMDD 统一口径）

背景：margin_market 混入两种日期格式（旧 akshare '20260911' / 东财明细归集早期写入的 '2026.09.11'），
      导致同一天可能两行、按年统计失真、消费端（substr(date,1,7)）解析错误。
处理： 全库 date  去掉非数字字符取前 8 位； 同 (date,market) 保留「信息更全」的一行
      （source 优先级 eastmoney > akshare；再比非空字段数）； 重建主键去重。
用法：python data/normalize_margin_dates.py [--dry-run]
"""
import argparse, sqlite3, sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "rzrq_full.db"
COLS = ["date", "market", "fin_balance", "fin_buy", "short_volume", "short_amount",
        "short_sell_volume", "total_balance", "source", "updated_at"]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); args = ap.parse_args()
    con = sqlite3.connect(str(DB), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    before = con.execute("SELECT COUNT(*) FROM margin_market").fetchone()[0]
    rows = con.execute("SELECT " + ",".join(COLS) + " FROM margin_market").fetchall()
    best = {}
    for r in rows:
        d = "".join(ch for ch in str(r[0] or "") if ch.isdigit())[:8]
        if len(d) != 8:
            continue
        mk = ("BJSE" if "北" in str(r[1]) else r[1])
        key = (d, mk)
        nonnull = sum(1 for v in r[2:8] if v is not None)
        src_rank = 1 if str(r[8]) == "eastmoney" else 0
        score = (src_rank, nonnull)
        if key not in best or score > best[key][0]:
            best[key] = (score, (d, mk) + r[2:])
    out = [v[1] for v in best.values()]
    print(f"before={before} after_dedup={len(out)} dropped={before - len(out)}")
    if args.dry_run:
        return 0
    con.execute("BEGIN IMMEDIATE")
    con.execute("DELETE FROM margin_market")
    con.executemany("INSERT OR REPLACE INTO margin_market VALUES (?,?,?,?,?,?,?,?,?,?)", out)
    con.commit()
    con.execute("DROP TABLE IF EXISTS margin_market_old")
    con.execute("VACUUM")
    after = con.execute("SELECT COUNT(*), COUNT(DISTINCT date), MIN(date), MAX(date) FROM margin_market").fetchone()
    print("after:", after)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

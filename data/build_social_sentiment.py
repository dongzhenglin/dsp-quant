# -*- coding: utf-8 -*-
r"""data/build_social_sentiment.py — 社交情绪日频资产（2026-12-04）

背景：现有「社交情绪」散落在 hot_rank.db（同花顺热榜 / 东财人气榜 / 同花顺历史）
与 sentiment_ext.db（财联社电报 / 涨停池），没有一张**按股票×日期**的可用特征表。
本脚本把它们归并成 `social_sentiment.db::stock_sentiment_daily`：

  date / code / ths_rank / ths_rank_chg / east_rank / east_rank_chg /
  hithink_rank / hithink_rank_chg / telegraph_mentions / limit_pool_cnt / source_flags

口径与边界：
  · 只读现有库，不联网、不伪造；
  · 热榜历史实测 **2026-09-01 起**（hot_rank_ths 2026-09-30 起、pop_rank_east 2026-11-06 起），
    电报 2026-01 起、涨停池 2024-06 起 ⇒ 表内日期跨度 = 各源并集，**不是每列都满**；
  · `rank_chg = 当日 rank − 上一可得日 rank`（负=排名上升）；跨源不做插值；
  · 这是**代理特征**，不是「账户级投资者分类」——后者无公开日频源（见 docs 数据边界）。

用法：
  python data/build_social_sentiment.py            # 重建
  python data/build_social_sentiment.py --since 2026-09-01
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

HOT = _CACHE_DIR / "hot_rank.db"
SENT = _CACHE_DIR / "sentiment_ext.db"
OUT = _CACHE_DIR / "social_sentiment.db"
CODE_RE = re.compile(r"\((\d{6})\.(?:SZ|SH|BJ)\)")


def _code(v) -> str:
    s = str(v or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if s.startswith(pre):
            s = s[3:]
    s = s.split(".")[0]
    return s.zfill(6) if s else ""


def _read(db: Path, sql: str, params=()) -> list:
    con = connect_ro(db, timeout=60)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def build(since: str = "2024-01-01") -> dict:
    # ---- 热榜 / 人气榜 / 同花顺历史 ----
    ths = {}
    for d, c, r in _read(HOT, "SELECT as_of, stock_code, rank FROM hot_rank_ths WHERE as_of>=?", (since,)):
        ths.setdefault((str(d)[:10], _code(c)), int(r))
    east = {}
    for d, c, r in _read(HOT, "SELECT as_of, stock_code, rank FROM pop_rank_east WHERE as_of>=?", (since,)):
        east.setdefault((str(d)[:10], _code(c)), int(r))
    hith = {}
    for d, c, r in _read(HOT, "SELECT as_of, ticker, rank FROM hot_rank_hithink_history WHERE as_of>=?", (since,)):
        hith.setdefault((str(d)[:10], _code(c)), int(r))

    # ---- 财联社电报：文本里出现 (600519.SH) 形式的股票代码 ----
    tel = {}
    for d, content in _read(SENT, "SELECT as_of, content FROM telegraph_cls WHERE as_of>=? AND content IS NOT NULL", (since,)):
        for c in CODE_RE.findall(str(content)):
            k = (str(d)[:10], _code(c))
            tel[k] = tel.get(k, 0) + 1

    # ---- 涨停池：股票当天在池中的次数（同一票可能多行，按 1 计） ----
    pool = {}
    for d, c in _read(SENT, "SELECT as_of, code FROM pool_rows_kph WHERE as_of>=?", (since,)):
        pool[(str(d)[:10], _code(c))] = 1

    keys = set(ths) | set(east) | set(hith) | set(tel) | set(pool)
    # rank_chg：按 code 的日期序列差分
    def _chg(m: dict) -> dict:
        out = {}
        by_code = {}
        for (d, c), r in m.items():
            by_code.setdefault(c, []).append((d, r))
        for c, rows in by_code.items():
            rows.sort()
            prev = None
            for d, r in rows:
                out[(d, c)] = (r - prev) if prev is not None else None
                prev = r
        return out

    ths_chg, east_chg, hith_chg = _chg(ths), _chg(east), _chg(hith)
    rows = []
    for d, c in sorted(keys):
        flags = []
        if (d, c) in ths:
            flags.append("ths")
        if (d, c) in east:
            flags.append("east")
        if (d, c) in hith:
            flags.append("hithink")
        if (d, c) in tel:
            flags.append("telegraph")
        if (d, c) in pool:
            flags.append("limit_pool")
        rows.append((d, c, ths.get((d, c)), ths_chg.get((d, c)),
                     east.get((d, c)), east_chg.get((d, c)),
                     hith.get((d, c)), hith_chg.get((d, c)),
                     tel.get((d, c), 0), pool.get((d, c), 0), ",".join(flags)))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(OUT)
    con.execute("""CREATE TABLE IF NOT EXISTS stock_sentiment_daily (
        date TEXT NOT NULL, code TEXT NOT NULL,
        ths_rank INTEGER, ths_rank_chg INTEGER,
        east_rank INTEGER, east_rank_chg INTEGER,
        hithink_rank INTEGER, hithink_rank_chg INTEGER,
        telegraph_mentions INTEGER DEFAULT 0,
        limit_pool_cnt INTEGER DEFAULT 0,
        source_flags TEXT,
        PRIMARY KEY (date, code))""")
    con.execute("DELETE FROM stock_sentiment_daily")
    con.executemany(
        "INSERT OR REPLACE INTO stock_sentiment_daily VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE INDEX IF NOT EXISTS idx_ssd_code_date ON stock_sentiment_daily(code, date)")
    con.commit()
    n = con.execute("SELECT COUNT(*), MIN(date), MAX(date), COUNT(DISTINCT code) FROM stock_sentiment_daily").fetchone()
    con.close()
    return {"rows": n[0], "start": n[1], "end": n[2], "codes": n[3],
            "source": {"ths": len(ths), "east": len(east), "hithink": len(hith),
                       "telegraph": len(tel), "limit_pool": len(pool)}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2024-01-01")
    args = ap.parse_args()
    r = build(args.since)
    print(f"social_sentiment.db: {r['rows']} 行 / {r['codes']} 只 / {r['start']}~{r['end']}")
    print("  源覆盖:", r["source"])
    print(f"  输出: {OUT}")
    print(f"rows={r['rows']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

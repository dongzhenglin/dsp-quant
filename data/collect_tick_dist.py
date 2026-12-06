# -*- coding: utf-8 -*-
r"""data/collect_tick_dist.py — 单笔金额分布（前向采集，2026-12-04）

现实边界：腾讯逐笔（`stock.gtimg.cn/data/index.php`）**只有最近一个交易日**，没有历史；
因此本脚本是**前向采集器**：每天收盘后跑一次，逐日累积 `tick_dist.db::tick_dist_daily`。

每只股票每日聚合（连续竞价 ≤15:00:59；盘后单独计数）：
  n_trades / amount_total / avg_amount / max_amount / p50 / p90 / p99
  五档单笔金额（<1万 / 1-5万 / 5-20万 / 20-100万 / >100万）笔数与金额
  主动买/主动卖大单（≥20万）金额与净额
  与 bars.db 当日成交额的比值（口径核对，不通过也记录不丢弃）

用法：
  python data/collect_tick_dist.py --limit 20        # 按 20 日均额取前 20 只
  python data/collect_tick_dist.py --codes 600519,000001
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

OUT = _CACHE_DIR / "tick_dist.db"
BARS = _CACHE_DIR / "bars.db"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "Chrome/124.0 Safari/537.36")
TICK_URL = "https://stock.gtimg.cn/data/index.php"
MAX_PAGES = 300
SESSION_END = "15:00:59"
BUCKETS = ((0, 1e4, "lt1w"), (1e4, 5e4, "1w_5w"), (5e4, 2e5, "5w_20w"),
           (2e5, 1e6, "20w_100w"), (1e6, 1e18, "gt100w"))
LARGE = 2e5


def _prefix(code: str) -> str:
    c = str(code).strip().upper()
    c = c.replace("SH.", "").replace("SZ.", "").replace("BJ.", "").split(".")[0].zfill(6)
    if c.startswith(("6", "5", "9")):
        return "sh" + c
    return "sz" + c


def _code6(code: str) -> str:
    c = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if c.startswith(pre):
            c = c[3:]
    return c.split(".")[0].zfill(6)


def fetch_ticks(code: str) -> list:
    import requests
    symbol = _prefix(code)
    rows = []
    with requests.Session() as s:
        s.headers.update({"User-Agent": UA, "Referer": "https://gu.qq.com/"})
        for page in range(MAX_PAGES):
            r = s.get(TICK_URL, params={"appn": "detail", "action": "data", "c": symbol, "p": page},
                      timeout=15)
            text = r.content.decode("gbk", "replace").strip()
            if not text:
                break
            m = re.fullmatch(rf'v_detail_data_{symbol}=\[(\d+),"([^"]*)"\];?', text)
            if not m or int(m.group(1)) != page:
                raise RuntimeError(f"腾讯逐笔 {symbol} 第 {page} 页格式异常: {text[:80]!r}")
            payload = m.group(2)
            if not payload:
                break
            for item in payload.split("|"):
                p = item.split("/")
                if len(p) != 7:
                    raise RuntimeError(f"腾讯逐笔 {symbol} 字段数 {len(p)}: {item!r}")
                rows.append({"seq": int(p[0]), "time": p[1], "price": float(p[2]),
                             "volume": float(p[4]), "amount": float(p[5]), "side": p[6]})
            time.sleep(0.05)
    return rows


def _latest_date() -> str:
    con = connect_ro(BARS, timeout=30)
    try:
        return con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    finally:
        con.close()


def _bar_amount(code: str, date: str):
    con = connect_ro(BARS, timeout=30)
    try:
        row = con.execute(
            "SELECT amount FROM daily_bar WHERE code=? AND date=? AND adjust='none'",
            (code, date)).fetchone()
    finally:
        con.close()
    return float(row[0]) if row and row[0] else None


def _universe(limit: int, offset: int = 0) -> list:
    con = connect_ro(BARS, timeout=60)
    try:
        last = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
        rows = con.execute(
            "SELECT code, AVG(amount) a FROM daily_bar WHERE adjust='qfq' AND date>=("
            "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT 1 OFFSET 19) "
            "AND (code LIKE '%.SZ' OR code LIKE '%.SH') AND code NOT LIKE 'SH.000%' "
            "AND code NOT LIKE 'SZ.399%' AND substr(code,1,3) NOT IN ('200','900') "
            "GROUP BY code ORDER BY a DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


def aggregate(code: str, date: str, rows: list) -> dict:
    import numpy as np
    sess = [r for r in rows if r["time"] <= SESSION_END]
    after = [r for r in rows if r["time"] > SESSION_END]
    amts = np.array([r["amount"] for r in sess if r["amount"] > 0], dtype=float)
    n = len(amts)
    d = {"date": date, "code": _code6(code), "n_trades": n,
         "amount_total": float(amts.sum()) if n else 0.0,
         "avg_amount": float(amts.mean()) if n else None,
         "max_amount": float(amts.max()) if n else None,
         "p50": float(np.percentile(amts, 50)) if n else None,
         "p90": float(np.percentile(amts, 90)) if n else None,
         "p99": float(np.percentile(amts, 99)) if n else None}
    for lo, hi, tag in BUCKETS:
        sub = amts[(amts >= lo) & (amts < hi)]
        d[f"n_{tag}"] = int(len(sub))
        d[f"amt_{tag}"] = float(sub.sum()) if len(sub) else 0.0
    buy = float(sum(r["amount"] for r in sess if r["side"] == "B" and r["amount"] >= LARGE))
    sell = float(sum(r["amount"] for r in sess if r["side"] == "S" and r["amount"] >= LARGE))
    d.update({"buy_large_amt": buy, "sell_large_amt": sell, "net_large_amt": buy - sell,
              "n_after": len(after), "amt_after": float(sum(r["amount"] for r in after)),
              "source": "tencent_tick", "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    ba = _bar_amount(code, date)
    d["bar_amount"] = ba
    d["amt_ratio"] = (d["amount_total"] / ba) if (ba and ba > 0) else None
    return d


def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS tick_dist_daily (
        date TEXT NOT NULL, code TEXT NOT NULL,
        n_trades INTEGER, amount_total REAL, avg_amount REAL, max_amount REAL,
        p50 REAL, p90 REAL, p99 REAL,
        n_lt1w INTEGER, amt_lt1w REAL, n_1w_5w INTEGER, amt_1w_5w REAL,
        n_5w_20w INTEGER, amt_5w_20w REAL, n_20w_100w INTEGER, amt_20w_100w REAL,
        n_gt100w INTEGER, amt_gt100w REAL,
        buy_large_amt REAL, sell_large_amt REAL, net_large_amt REAL,
        n_after INTEGER, amt_after REAL, bar_amount REAL, amt_ratio REAL,
        source TEXT, fetched_at TEXT, PRIMARY KEY (date, code))""")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--offset", type=int, default=0, help="按 20 日均额排序的偏移（0=头部；300≈中段）")
    ap.add_argument("--codes", default="")
    ap.add_argument("--date", default=None, help="仅记录用（逐笔只有最近交易日）")
    args = ap.parse_args()
    date = args.date or _latest_date()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or _universe(args.limit, args.offset)
    con = sqlite3.connect(OUT)
    ensure(con)
    ok = fail = 0
    for i, code in enumerate(codes, 1):
        try:
            rows = fetch_ticks(code)
            if not rows:
                raise RuntimeError("逐笔为空（停牌/未开盘/非交易日）")
            d = aggregate(code, date, rows)
            cols = list(d.keys())
            con.execute(f"INSERT OR REPLACE INTO tick_dist_daily ({','.join(cols)}) "
                        f"VALUES ({','.join('?' * len(cols))})", [d[c] for c in cols])
            con.commit()
            ok += 1
            print(f"[{i}/{len(codes)}] {code} n={d['n_trades']} amt={d['amount_total']/1e8:.2f}亿 "
                  f"avg={d['avg_amount']:.0f} ratio={d['amt_ratio']}", flush=True)
        except Exception as e:
            fail += 1
            print(f"[{i}/{len(codes)}] {code} FAIL {type(e).__name__}: {str(e)[:100]}", flush=True)
    n = con.execute("SELECT COUNT(*), COUNT(DISTINCT date), COUNT(DISTINCT code) FROM tick_dist_daily").fetchone()
    con.close()
    print(f"tick_dist.db: {n[0]} 行 / {n[1]} 日 / {n[2]} 只；本轮 ok={ok} fail={fail}")
    print(f"rows={n[0]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

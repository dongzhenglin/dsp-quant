# -*- coding: utf-8 -*-
r"""strategy/social_attention.py — 社交热度/拥挤风险旗（2026-12-04）

数据：`social_sentiment.db::stock_sentiment_daily`
  · `limit_pool_cnt`（涨停池，2024-06~2026-09）
  · `telegraph_mentions`（财联社电报，2026-01~）
  · `ths_rank/east_rank/hithink_rank`（热榜，2026-09~）

定位：**风险旗/披露，不是买入因子**。
证据（2026-12-04 快筛）：`soc_limit` 60d ICIR **−0.736**（涨停池越拥挤，后续 60d 越跑输），
但覆盖仅 0.8% ⇒ 只能对“已经热”的候选做**拥挤提示/降权建议**，不能做宽截面因子。

用法：
  from strategy.social_attention import annotate
  annotate(items, "2026-12-04")
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

DB = _CACHE_DIR / "social_sentiment.db"


def _code6(code) -> str:
    c = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if c.startswith(pre):
            c = c[3:]
    return c.split(".")[0].zfill(6) if c else ""


def load_attention(codes, date: str, days: int = 45, db_path=None) -> dict:
    """近 days 个自然日的社交热度；limit_pool 过期（>10 日）→ None，不填 0。"""
    cs = sorted({_code6(c) for c in (codes or []) if c})
    if not cs or not date:
        return {}
    p = Path(db_path or DB)
    if not p.exists():
        return {}
    try:
        end = datetime.strptime(str(date)[:10], "%Y-%m-%d")
    except Exception:
        end = datetime.now()
    since = (end - timedelta(days=int(days))).strftime("%Y-%m-%d")
    until = end.strftime("%Y-%m-%d")
    ph = ",".join("?" * len(cs))
    con = connect_ro(p, timeout=30)
    try:
        rows = con.execute(
            f"SELECT date, code, ths_rank, east_rank, hithink_rank, telegraph_mentions, limit_pool_cnt "
            f"FROM stock_sentiment_daily WHERE code IN ({ph}) AND date>=? AND date<=?",
            (*cs, since, until)).fetchall()
        lp_max = con.execute(
            "SELECT MAX(date) FROM stock_sentiment_daily WHERE limit_pool_cnt>0").fetchone()[0]
    finally:
        con.close()
    out = {}
    for d, code, ths, east, hithink, tel, lp in rows:
        c6 = _code6(code)
        r = out.setdefault(c6, {"limit_20d": 0, "tel_20d": 0, "rank_min": None,
                                "hot_days": 0, "last_date": str(d)[:10]})
        r["limit_20d"] += int(lp or 0)
        r["tel_20d"] += int(tel or 0)
        ranks = [x for x in (ths, east, hithink) if x is not None]
        if ranks:
            r["rank_min"] = min(ranks) if r["rank_min"] is None else min(r["rank_min"], min(ranks))
            r["hot_days"] += 1
        r["last_date"] = max(r["last_date"], str(d)[:10])
    # limit_pool 过期（最新有数据的日期早于查询日 10 天以上）⇒ None，不假装 0
    stale = bool(lp_max is None or str(lp_max)[:10] < (end - timedelta(days=10)).strftime("%Y-%m-%d"))
    for c6, r in out.items():
        r["limit_stale"] = stale
        if stale:
            r["limit_20d"] = None
        rank = r.get("rank_min")
        r["social_crowding"] = bool((r.get("limit_20d") or 0) >= 3 or (rank is not None and rank <= 10))
        r["social_attention"] = bool((r.get("tel_20d") or 0) > 0 or rank is not None)
    return out


def annotate(items, date: str, days: int = 45, db_path=None) -> list:
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return items
    a = load_attention([x.get("code") for x in items], date, days, db_path)
    for it in items:
        c6 = _code6(it.get("code"))
        r = a.get(c6) or {}
        it["social_limit_20d"] = r.get("limit_20d")
        it["social_tel_20d"] = r.get("tel_20d")
        it["social_rank_min"] = r.get("rank_min")
        it["social_crowding"] = r.get("social_crowding")
        it["social_attention"] = r.get("social_attention")
        it["social_asof"] = r.get("last_date")
        it["social_limit_stale"] = r.get("limit_stale")
    return items


def main() -> int:
    import argparse, json
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="")
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    print(json.dumps(load_attention(codes, date), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

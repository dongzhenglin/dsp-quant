# -*- coding: utf-8 -*-
r"""data/build_option_iv.py — 中金所股指期权 IV 反算（2026-12-04）

背景：`futures.db::option_bars` 的 CFE（IO/HO/MO）`implied_vol` **100% 为 NULL**
（G6 已登记）；商品期权（CZC/GFE）有 IV，但股指期权没有。
本脚本用 Black-Scholes 从**结算价**反算 IV，写入独立库 `option_iv.db`（不改原表）：

  option_iv(symbol, trade_date, underlying, option_type, strike, expiry,
            spot, iv, delta, method, source)

口径与边界：
  · 标的收盘：`bars.db` 的 `SH.000300` / `SH.000016` / `SH.000852`（不复权）；
  · 期权价：`settle` 优先，缺失用 `close`；欧式 Black-Scholes；
  · 到期日：合约月第三个周五（遇节假日未调整——近似，报告披露）；
  · 无风险利率 r=2%、股息率 q=0（可 CLI 覆盖）；
  · 只做 CFE（IO/HO/MO）；SHF/INE 商品期权不在本脚本范围；
  · 反算不收敛/低于内在价值 → iv=NULL，不伪造。

用法：
  python data/build_option_iv.py --start 2026-12-01 --end 2026-12-03
  python data/build_option_iv.py                  # 全历史（2019-12-23~）
"""
from __future__ import annotations

import argparse
import math
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

FUT = _CACHE_DIR / "futures.db"
BARS = _CACHE_DIR / "bars.db"
OUT = _CACHE_DIR / "option_iv.db"
PAT = re.compile(r"^([A-Z]{2})(\d{2})(\d{2})([CP])(\d+(?:\.\d+)?)\.CFE$")
UND = {"000300.SH": "SH.000300", "000016.SH": "SH.000016", "000852.SH": "SH.000852"}


def _norm_cdf(x):
    try:
        from scipy.special import ndtr
        return ndtr(x)
    except Exception:
        return np.vectorize(lambda v: 0.5 * (1.0 + math.erf(v / math.sqrt(2.0))))(x)


def _third_friday(y: int, m: int) -> date:
    d = date(y, m, 1)
    first_fri = d + timedelta(days=(4 - d.weekday()) % 7)
    return first_fri + timedelta(days=14)


def _bs(S, K, T, r, q, sigma, typ):
    """向量化 BS 价格/Delta。typ: 1=call, 0=put。"""
    with np.errstate(divide="ignore", invalid="ignore"):
        d1 = (np.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * np.sqrt(T))
        d2 = d1 - sigma * np.sqrt(T)
        dfq, dfr = np.exp(-q * T), np.exp(-r * T)
        call = S * dfq * _norm_cdf(d1) - K * dfr * _norm_cdf(d2)
        put = K * dfr * _norm_cdf(-d2) - S * dfq * _norm_cdf(-d1)
        price = np.where(typ == 1, call, put)
        delta = np.where(typ == 1, dfq * _norm_cdf(d1), dfq * (_norm_cdf(d1) - 1.0))
    return price, delta


def _iv(S, K, T, r, q, price, typ, iters=80):
    """二分法反算 IV（向量化）；返回 (iv, converged)。"""
    n = len(S)
    lo = np.full(n, 1e-4)
    hi = np.full(n, 5.0)
    intrinsic = np.where(typ == 1, np.maximum(S - K * np.exp(-r * T), 0.0),
                         np.maximum(K * np.exp(-r * T) - S, 0.0))
    valid = np.isfinite(price) & (price > intrinsic + 1e-10) & (S > 0) & (K > 0) & (T > 0)
    for _ in range(iters):
        mid = (lo + hi) / 2.0
        p, _ = _bs(S, K, T, r, q, mid, typ)
        below = p < price
        lo = np.where(below, mid, lo)
        hi = np.where(below, hi, mid)
    iv = (lo + hi) / 2.0
    return np.where(valid, iv, np.nan), valid


def _spots(underlyings: set, start: str, end: str) -> dict:
    out = {}
    con = connect_ro(BARS, timeout=60)
    try:
        ph = ",".join("?" * len(underlyings))
        rows = con.execute(
            f"SELECT code, date, close FROM daily_bar WHERE adjust='none' "
            f"AND date>=? AND date<=? AND code IN ({ph})", (start, end, *underlyings)).fetchall()
    finally:
        con.close()
    for c, d, px in rows:
        out[(str(d)[:10], c)] = float(px) if px else None
    return out


def build(start: str, end: str, r: float = 0.02, q: float = 0.0, limit: int = 0) -> dict:
    con = connect_ro(FUT, timeout=120)
    try:
        rows = con.execute(
            "SELECT symbol, trade_date, underlying_symbol, option_type, strike, settle, close "
            "FROM option_bars WHERE exchange='CFE' AND trade_date>=? AND trade_date<=? "
            "AND settle IS NOT NULL AND settle>0", (start, end)).fetchall()
    finally:
        con.close()
    if limit:
        rows = rows[:limit]
    parsed = []
    for sym, td, und, typ, K, settle, close in rows:
        m = PAT.match(str(sym))
        if not m:
            continue
        yy, mm = int(m.group(2)), int(m.group(3))
        y = 2000 + yy
        exp = _third_friday(y, mm)
        td_s = str(td)[:10]
        if exp <= date.fromisoformat(td_s):
            continue
        T = (exp - date.fromisoformat(td_s)).days / 365.0
        parsed.append((sym, td_s, und, 1 if typ == "C" else 0, float(K), float(settle), T, str(exp)))
    if not parsed:
        return {"rows": 0, "start": start, "end": end}
    spots = _spots({UND.get(p[2]) for p in parsed if p[2] in UND}, start, end)
    # 按 (date, underlying, expiry) 分组向量化
    groups = {}
    for p in parsed:
        groups.setdefault((p[1], p[2], p[7]), []).append(p)
    out_rows = []
    for (td, und, exp), ps in groups.items():
        spot = spots.get((td, UND.get(und)))
        if not spot:
            continue
        S = np.full(len(ps), spot, dtype=float)
        K = np.array([p[4] for p in ps], dtype=float)
        T = np.array([p[6] for p in ps], dtype=float)
        P = np.array([p[5] for p in ps], dtype=float)
        typ = np.array([p[3] for p in ps], dtype=int)
        iv, ok = _iv(S, K, T, r, q, P, typ)
        _, delta = _bs(S, K, T, r, q, np.where(np.isfinite(iv), iv, 0.3), typ)
        for i, p in enumerate(ps):
            out_rows.append((p[0], td, und, "C" if p[3] == 1 else "P", p[4], exp, spot,
                             float(iv[i]) if ok[i] else None,
                             float(delta[i]) if ok[i] else None,
                             "black_scholes", "futures.db::option_bars"))
    con = sqlite3.connect(OUT)
    con.execute("""CREATE TABLE IF NOT EXISTS option_iv (
        symbol TEXT NOT NULL, trade_date TEXT NOT NULL, underlying TEXT,
        option_type TEXT, strike REAL, expiry TEXT, spot REAL,
        iv REAL, delta REAL, method TEXT, source TEXT,
        PRIMARY KEY (symbol, trade_date))""")
    con.executemany("INSERT OR REPLACE INTO option_iv VALUES (?,?,?,?,?,?,?,?,?,?,?)", out_rows)
    con.commit()
    n = con.execute("SELECT COUNT(*), SUM(iv IS NOT NULL) FROM option_iv").fetchone()
    con.close()
    return {"rows": len(out_rows), "iv_ok": int(n[1] or 0), "start": start, "end": end}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2019-12-23")
    ap.add_argument("--end", default="2026-12-03")
    ap.add_argument("--recent-days", type=int, default=0,
                    help="只算最近 N 个自然日（日链用；0=按 --start/--end）")
    ap.add_argument("--r", type=float, default=0.02)
    ap.add_argument("--q", type=float, default=0.0)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    start, end = args.start, args.end
    if args.recent_days:
        con = connect_ro(FUT, timeout=30)
        try:
            end = con.execute("SELECT MAX(trade_date) FROM option_bars WHERE exchange='CFE'").fetchone()[0]
        finally:
            con.close()
        try:
            start = (date.fromisoformat(str(end)[:10]) -
                     timedelta(days=int(args.recent_days) * 2 + 5)).isoformat()
        except Exception:
            start = args.start
    r = build(start, end, args.r, args.q, args.limit)
    print(json_dumps(r))
    print(f"option_iv.db: {OUT}")
    print(f"rows={r['rows']}")
    return 0


def json_dumps(d):
    import json
    return json.dumps(d, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())

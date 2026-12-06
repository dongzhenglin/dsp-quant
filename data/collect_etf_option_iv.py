# -*- coding: utf-8 -*-
r"""data/collect_etf_option_iv.py — ETF 期权 IV 前向快照（2026-12-04）

背景：ETF 期权（50/300/500/科创50）**没有历史 `option_bars`**，新浪 `sina_option_greeks`
只给当前快照。本脚本是**前向采集器**：每天收盘后抓一次，逐日累积 `etf_option_iv.db`。

口径：
  · 合约清单：新浪 `StockOptionService.getStockName` + `OP_UP_/OP_DOWN_`；
  · 每张合约：`CON_SO_` 返回 last/strike/volume（按位置解析，见下）；
  · 标的现价：新浪 `sh510050` 等实时快照；
  · IV：**本地 Black-Scholes 反算**（不用新浪 iv 字段——字段位置歧义，实测 raw[9]=0.001
    对一张 last=0.279 的期权不可能是 IV）；欧式 BS，r=2%、q=0；
  · 到期：合约月**第四个周三**（ETF 期权规则；节假日未调整，近似）；
  · 只做近月（`--months 1`，可调）；前向、不可回补。

用法：
  python data/collect_etf_option_iv.py                 # 4 个标的 × 近月
  python data/collect_etf_option_iv.py --months 2
"""
from __future__ import annotations

import argparse
import math
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402

OUT = _CACHE_DIR / "etf_option_iv.db"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "Chrome/124.0 Safari/537.36")
HDR = {"Referer": "https://stock.finance.sina.com.cn/", "User-Agent": UA}
UNDS = {"510050": "50ETF", "510300": "300ETF", "510500": "500ETF", "588000": "科创50ETF"}
URL_MONTH = ("https://stock.finance.sina.com.cn/futures/api/openapi.php/"
             "StockOptionService.getStockName?exchange=null&cate={cate}")


def _f(x):
    try:
        return float(x)
    except Exception:
        return None


def _opt_list(param: str) -> list:
    import requests
    r = requests.get(f"https://hq.sinajs.cn/list={param}", headers=HDR, timeout=15)
    r.encoding = "gbk"
    t = r.text
    return t.split('"')[1].split(",") if '"' in t else []


def _quote(symbol: str):
    v = _opt_list(symbol)
    return _f(v[3]) if len(v) > 3 else None


def _months(underlying: str, cate: str) -> list:
    import requests
    try:
        d = requests.get(URL_MONTH.format(cate=cate), headers=HDR, timeout=15).json()
        ms = d["result"]["data"]["contractMonth"]
    except Exception:
        return []
    out = []
    for m in ms:
        s = str(m).replace("-", "")[2:]
        if len(s) == 4 and s not in out:
            out.append(s)
    return out


def _fourth_wednesday(y: int, m: int) -> date:
    d = date(y, m, 1)
    first_wed = d + timedelta(days=(2 - d.weekday()) % 7)
    return first_wed + timedelta(days=21)


def _bs_iv(S, K, T, r, q, price, typ, iters=80):
    from math import erf, sqrt
    def nd(x):
        return 0.5 * (1.0 + erf(x / sqrt(2.0)))
    intrinsic = max(S - K * math.exp(-r * T), 0.0) if typ == "C" else \
        max(K * math.exp(-r * T) - S, 0.0)
    if not (S > 0 and K > 0 and T > 0 and price > intrinsic + 1e-10):
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(iters):
        mid = (lo + hi) / 2.0
        d1 = (math.log(S / K) + (r - q + 0.5 * mid * mid) * T) / (mid * math.sqrt(T))
        d2 = d1 - mid * math.sqrt(T)
        if typ == "C":
            p = S * math.exp(-q * T) * nd(d1) - K * math.exp(-r * T) * nd(d2)
        else:
            p = K * math.exp(-r * T) * nd(-d2) - S * math.exp(-q * T) * nd(-d1)
        if p < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def collect(months_n: int = 1, r: float = 0.02) -> dict:
    rows = []
    today = datetime.now().strftime("%Y-%m-%d")
    for und, cate in UNDS.items():
        spot = _quote("sh" + und)
        if not spot:
            continue
        ms = _months(und, cate)[:max(1, months_n)]
        for m in ms:
            y, mo = 2000 + int(m[:2]), int(m[2:])
            try:
                expiry = _fourth_wednesday(y, mo)
            except Exception:
                continue
            T = (expiry - date.today()).days / 365.0
            if T <= 0:
                continue
            for flag, typ in (("OP_UP_", "C"), ("OP_DOWN_", "P")):
                codes = [c.replace("CON_OP_", "") for c in _opt_list(f"{flag}{und}{m}")
                         if str(c).startswith("CON_OP_")]
                for code in codes:
                    v = _opt_list(f"CON_SO_{code}")
                    if len(v) < 16:
                        continue
                    # raw: 0 name / 4 volume / 5 delta / 6 gamma / 7 theta / 8 rho / 9 vega
                    #      10 (iv? 歧义) / 11 (high/low) / 12 trade_code / 13 strike / 14 last / 15 theory
                    strike = _f(v[13])
                    last = _f(v[14])
                    vol = _f(v[4])
                    if not strike or not last or last <= 0:
                        continue
                    iv = _bs_iv(float(spot), float(strike), T, r, 0.0, float(last), typ)
                    rows.append((today, und, code, m, typ, float(strike),
                                 round(iv, 6) if iv is not None else None,
                                 float(last), int(vol or 0), "C" if typ == "C" else "P",
                                 "sina_etf_option", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                    time.sleep(0.03)
    con = sqlite3.connect(OUT)
    con.execute("""CREATE TABLE IF NOT EXISTS etf_option_iv (
        date TEXT NOT NULL, underlying TEXT NOT NULL, contract TEXT NOT NULL,
        month TEXT, option_type TEXT, strike REAL, iv REAL, last REAL, volume INTEGER,
        cp TEXT, source TEXT, fetched_at TEXT,
        PRIMARY KEY (date, contract))""")
    con.executemany("INSERT OR REPLACE INTO etf_option_iv VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    n = con.execute("SELECT COUNT(*), COUNT(DISTINCT date), COUNT(DISTINCT underlying) "
                    "FROM etf_option_iv").fetchone()
    con.close()
    return {"rows": len(rows), "total": n[0], "dates": n[1], "underlyings": n[2]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=1)
    ap.add_argument("--r", type=float, default=0.02)
    args = ap.parse_args()
    r = collect(args.months, args.r)
    print(f"etf_option_iv.db: 本轮 {r['rows']} 行 / 全库 {r['total']} 行 / "
          f"{r['dates']} 日 / {r['underlyings']} 标的")
    print(f"  {OUT}")
    print(f"rows={r['rows']}")
    return 0 if r["rows"] else 1


if __name__ == "__main__":
    sys.exit(main())

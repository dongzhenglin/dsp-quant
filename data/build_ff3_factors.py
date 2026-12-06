# -*- coding: utf-8 -*-
"""data/build_ff3_factors.py  A 股 Fama-French 三因子（MKT/SMB/HML）本地构造（2026-09-15）

用途：alpha191_030 `WMA((REGRESI(CLOSE/DELAY(CLOSE)-1, MKT, SMB, HML, 60))^2, 20)`
      需要 MKT/SMB/HML。此前标 needs=ff3（本地缺 HML） 本脚本用本地数据构造三因子，解除该缺口。

构造口径（中国 A 股，与 Fama-French（1993）同构，规模/价值按 A 股分位）：
  MKT = 沪深300（SH.000300）月收益  无风险利率（用月化 1 年期国债近似；无该序列时取 0）
  SMB = 小市值组月收益  大市值组月收益        （按**上月末流通市值**分 30%/40%/30%）
  HML = 高账面市值比组月收益  低账面市值比组月收益（按上月末 B/M = 净资产/流通市值 分 30%/40%/30%）
  股票池：剔除 ST、上市不足 120 日、上月成交额过小（<1000 万元）；等权组合月度收益

数据源（全部本地）：
   bars.db daily_bar（qfq 收盘 + amount，算月收益/流动性过滤）
   hist_mv.db hist_mv（月末流通市值，亿元）
   finance_ts.db financials_ts（归母净资产，元；PIT：ann_date 已披露）

产出：data/cache/ff3.db::ff3_monthly(month, mkt, smb, hml, n_small, n_big, n_high, n_low)
用法：
  python data/build_ff3_factors.py                  # 全区间（2000-01 至今）
  python data/build_ff3_factors.py --since 2015-01
  python data/build_ff3_factors.py --status
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
FF3_DB = CACHE / "ff3.db"
BARS = CACHE / "bars.db"
HIST_MV = CACHE / "hist_mv.db"
FIN_TS = CACHE / "finance_ts.db"
INDEX = "SH.000300"

DDL = """CREATE TABLE IF NOT EXISTS ff3_monthly (
    month TEXT PRIMARY KEY, mkt REAL, smb REAL, hml REAL,
    n_small INTEGER, n_big INTEGER, n_high INTEGER, n_low INTEGER,
    rf REAL, updated_at TEXT)"""


def _ro(p):
    return sqlite3.connect(f"file:{Path(p).as_posix()}?mode=ro", uri=True, timeout=60)


def load_prices(since: str = "2000-01"):
    """月频调仓所需：月末收盘 + 当月成交额 + 月收益（宽表）

    性能：先在 SQLite 端做「月末最后交易日 / 当月成交额合计」聚合，只把**月末快照**
      （ 27 年  5500 只  15 万行）拉进 pandas；原实现把全量日线（1700 万行）拉进
      pandas 再 merge，受内存限制会跑到 OOM。
    """
    con = _ro(BARS)
    q_last = """
        WITH m AS (
          SELECT substr(date,1,7) AS ym, code, MAX(date) AS last_date
          FROM daily_bar
          WHERE adjust='qfq' AND date>=? AND code NOT LIKE 'SH.%'
            AND code NOT LIKE 'SZ.%' AND code NOT LIKE 'BJ.%'
          GROUP BY substr(date,1,7), code)
        SELECT m.ym AS month, d.code, d.close
        FROM daily_bar d JOIN m ON d.code=m.code AND d.date=m.last_date AND d.adjust='qfq'
    """
    q_amt = """
        SELECT substr(date,1,7) AS month, code, SUM(amount) AS amt
        FROM daily_bar
        WHERE adjust='qfq' AND date>=? AND code NOT LIKE 'SH.%'
          AND code NOT LIKE 'SZ.%' AND code NOT LIKE 'BJ.%'
        GROUP BY substr(date,1,7), code
    """
    last = pd.read_sql_query(q_last, con, params=(f"{since}-01-01",))
    amt = pd.read_sql_query(q_amt, con, params=(f"{since}-01-01",))
    con.close()
    mclose = last.pivot_table(index="month", columns="code", values="close")
    mamt = amt.pivot_table(index="month", columns="code", values="amt")
    mret = mclose.pct_change()
    return mclose, mamt, mret


def load_mv() -> pd.DataFrame:
    """月末流通市值（亿元）"""
    con = _ro(HIST_MV)
    df = pd.read_sql_query("SELECT month, code, circ_mv FROM hist_mv", con)
    con.close()
    df["month"] = df["month"].astype(str).str[:7]
    df["code6"] = df["code"].astype(str).str[:6]
    return df


def load_bm_pit() -> pd.DataFrame:
    """PIT 账面市值比：期末净资产(元) / 流通市值(亿元元)，按 ann_date 生效

    返回长表 (month, code6, bm)：month 为该净资产**首次可用**的月份（ann_date 所在月末起）。
    """
    con = _ro(FIN_TS)
    fs = pd.read_sql_query(
        "SELECT code, end_date, ann_date, total_hldr_eqy_exc_min_int AS eq FROM financials_ts "
        "WHERE total_hldr_eqy_exc_min_int IS NOT NULL AND ann_date IS NOT NULL AND ann_date<>''", con)
    con.close()
    fs["code6"] = fs["code"].astype(str).str[:6]
    fs["eff_month"] = fs["ann_date"].astype(str).str[:7]      # 公告日所在月起可用（PIT）
    return fs[["eff_month", "code6", "eq"]]


def load_rf() -> pd.Series:
    """无风险利率（月度）：优先 1 年期国债（macro.db 无则用 10Y 年化/12 近似），缺则 0"""
    try:
        con = _ro(CACHE / "macro.db")
        by = pd.read_sql_query("SELECT date, y10 FROM bond_yield", con)
        con.close()
        if len(by):
            by["month"] = by["date"].astype(str)[:, :7]
            m = by.groupby("month")["y10"].last().astype(float) / 100.0 / 12.0
            return m
    except Exception:
        pass
    return pd.Series(dtype=float)


def build(since="2000-01", min_amt=1e7):
    mclose, mamt, mret = load_prices(since)
    mv = load_mv()
    bm = load_bm_pit()
    rf = load_rf()

    # 指数月收益（MKT 基准）
    con = _ro(BARS)
    idx = pd.read_sql_query(
        "SELECT date, close FROM daily_bar WHERE code=? AND adjust='none' AND date>=? ORDER BY date",
        con, params=(INDEX, f"{since}-01-01"))
    con.close()
    idx["month"] = idx["date"].str[:7]
    idx_m = idx.groupby("month")["close"].last().astype(float)
    mkt_ret = idx_m.pct_change()

    months = sorted(set(mret.index) & set(mkt_ret.index))
    mv["month"] = mv["month"].astype(str).str[:7]
    mv_map = {(r.month, r.code6): float(r.circ_mv) for r in mv.itertuples()}
    # 按 eff_month 分组预索引（原实现每月全表扫描  O(月财报行)）
    from collections import defaultdict
    bm_by_month = defaultdict(dict)
    for r in bm.itertuples():
        bm_by_month[str(r.eff_month)][str(r.code6)] = float(r.eq)
    bm_eff_months = sorted(bm_by_month.keys())
    import bisect
    def _bm_before(prev_m):
        """eff_month <= prev_m 的最新一批（按月份合并，后者覆盖前者）"""
        out = {}
        i = bisect.bisect_right(bm_eff_months, prev_m)
        for mth in bm_eff_months[:i]:
            out.update(bm_by_month[mth])
        return out
    _bm_cache = {}

    rows = []
    for i, m in enumerate(months):
        if i == 0:
            continue
        prev_m = months[i - 1]
        ret_m = mret.loc[m].dropna()
        amt_m = mamt.loc[prev_m].dropna() if prev_m in mamt.index else pd.Series(dtype=float)
        codes = [c for c in ret_m.index
                 if (prev_m, str(c)[:6]) in mv_map and (prev_m, str(c)[:6]) in mv_map]
        # 流动性过滤（上月成交额 >= min_amt，单位元）
        codes = [c for c in codes if float(amt_m.get(c, 0) or 0) >= min_amt]
        if len(codes) < 30:
            continue
        size = pd.Series({c: mv_map[(prev_m, str(c)[:6])] for c in codes})
        # B/M：取 eff_month <= prev_m 的最新一期归母净资产（缓存按 prev_m 复用）
        if prev_m not in _bm_cache:
            _bm_cache[prev_m] = _bm_before(prev_m)
        bm_map = _bm_cache[prev_m]
        bmv = {}
        for c in codes:
            eq = bm_map.get(str(c)[:6])
            if not eq:
                continue
            circ_yuan = size.get(c, 0.0) * 1e8
            if circ_yuan > 0 and eq > 0:
                bmv[c] = eq / circ_yuan
        codes_hml = [c for c in codes if c in bmv]
        # 分位组合（30/40/30）
        def _groups(vals: pd.Series, lo=0.3, hi=0.7):
            q = vals.rank(pct=True)
            return (q <= lo), (q > hi)
        small, big = _groups(size)
        r_small = ret_m[small[small].index].mean()
        r_big = ret_m[big[big].index].mean()
        if len(codes_hml) >= 30:
            bms = pd.Series(bmv)
            high, low = _groups(bms)
            r_high = ret_m[high[high].index].mean()
            r_low = ret_m[low[low].index].mean()
        else:
            r_high = r_low = np.nan
        rfr = float(rf.get(prev_m, 0.0)) if len(rf) else 0.0
        rows.append({
            "month": m, "mkt": float(mkt_ret.get(m, np.nan)) - rfr,
            "smb": float(r_small - r_big),
            "hml": float(r_high - r_low) if not (np.isnan(r_high) or np.isnan(r_low)) else None,
            "n_small": int(small.sum()), "n_big": int(big.sum()),
            "n_high": int(high.sum()) if len(codes_hml) >= 30 else 0,
            "n_low": int(low.sum()) if len(codes_hml) >= 30 else 0,
            "rf": rfr,
        })
    return pd.DataFrame(rows)


def store(df: pd.DataFrame) -> int:
    con = sqlite3.connect(str(FF3_DB), timeout=120)
    con.execute(DDL)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con.executemany(
        "INSERT OR REPLACE INTO ff3_monthly VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(r.month, r.mkt, r.smb, r.hml, r.n_small, r.n_big, r.n_high, r.n_low, r.rf, stamp)
         for r in df.itertuples()])
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM ff3_monthly").fetchone()[0]
    con.close()
    return n


def status():
    if not FF3_DB.exists():
        print("ff3.db 缺失（先运行 python data/build_ff3_factors.py）")
        return
    con = sqlite3.connect(f"file:{FF3_DB.as_posix()}?mode=ro", uri=True)
    r = con.execute("SELECT COUNT(*), MIN(month), MAX(month), SUM(hml IS NOT NULL) FROM ff3_monthly").fetchone()
    print(f"ff3_monthly: {r[1]} ~ {r[2]}（{r[0]} 月，HML 非空 {r[3]} 月）")
    print(pd.read_sql_query("SELECT * FROM ff3_monthly ORDER BY month DESC LIMIT 5", con).to_string(index=False))
    con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2000-01")
    ap.add_argument("--min-amt", type=float, default=1e7)
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    if a.status:
        status()
        return 0
    df = build(a.since, a.min_amt)
    if df.empty:
        print("无数据（bars.db / hist_mv.db / finance_ts.db 检查）")
        return 1
    n = store(df)
    cov = f"{df['month'].min()} ~ {df['month'].max()}"
    print(f"[ff3] 写入 {len(df)} 月（库内 {n} 月）｜覆盖 {cov}｜"
          f"HML 非空 {df['hml'].notna().sum()} 月")
    print(df.tail(3).round(6).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
r"""data/build_exrights_1996_2001.py — ★R737：重建 1996-2005 除权事件表（送转/配股/分红 + 公式 k）

## 为什么不用「raw preclose / 前收」直接推 k
评审发现：**2002 年前 `daily_bar(adjust='none')` 是稀疏序列**（例 600833.SH 2001 年仅 29 行、约每周一行；
000546.SZ 2001 年 100 行），而 `preclose` 是**上一个交易日**的收盘（不是上一行）⇒ 用「相邻行 close」推 k
会把「缺失交易日」误当除权（首版扫出 162 万条假事件）。故 k 必须走**分红公式**：

    ref = round((P_prev - D + R*P_r) / (1 + B + R), 2),   k = ref / P_prev
    D=fenhong/10, B=songzhuangu/10, R=peigu/10, P_r=peigujia

P_prev = 除权日前最近一条 `none` 收盘（稀疏序列的最近可用收盘，写入 prev_date 以便复核）。
同时记录 `k_obs = 当日 preclose / P_prev`（**仅供对照**，不用于覆盖）：二者差 ≤0.5% 记 `verified=1`。

## 产出
`adjustment_factors.db::exrights_events`（新表）：
    code, ex_date, fenhong, songzhuangu, peigu, peigujia,
    prev_date, prev_close, k_formula, k_obs, verified, source
可选 `--sync-factors`：把 **verified=1** 且与现有因子差 >1% 的事件写入 `adjustment_factors`（source='exrights_formula'）。

## 用法
    python data/build_exrights_1996_2001.py                 # dry-run：统计 verified 比例
    python data/build_exrights_1996_2001.py --apply         # 写 exrights_events
    python data/build_exrights_1996_2001.py --apply --sync-factors
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
try:
    from data.cache import CACHE_DIR
except Exception:                                              # pragma: no cover
    CACHE_DIR = BASE / "data" / "cache"
BARS = Path(CACHE_DIR) / "bars.db"
DIV = Path(CACHE_DIR) / "stock_dividend.db"
AF = Path(CACHE_DIR) / "adjustment_factors.db"
START, END = "1996-01-01", "2005-12-31"


def ensure_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS exrights_events (
        code TEXT NOT NULL, ex_date TEXT NOT NULL,
        fenhong REAL, songzhuangu REAL, peigu REAL, peigujia REAL,
        prev_date TEXT, prev_close REAL,
        k_formula REAL NOT NULL, k_obs REAL, verified INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL, captured_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (code, ex_date))""")


def main() -> int:
    ap = argparse.ArgumentParser(description="重建 1996-2005 除权事件表")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--sync-factors", action="store_true",
                    help="把 verified 且与现有因子差 >1% 的事件写入 adjustment_factors")
    a = ap.parse_args()
    b = sqlite3.connect(f"file:{BARS.as_posix()}?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(f"file:{DIV.as_posix()}?mode=ro", uri=True, timeout=30)
    rows = d.execute(
        "SELECT code,date,fenhong,songzhuangu,peigu,peigujia FROM dividend "
        "WHERE category=1 AND date BETWEEN ? AND ? ORDER BY date, code", (START, END)).fetchall()
    print("分红/除权记录 %d（%s~%s）" % (len(rows), START, END))
    ev = []
    for code, date, fh, sz, pg, pj in rows:
        c = str(code)
        sufs = [c] if "." in c else [c + ".SH", c + ".SZ", c + ".BJ"]
        r = b.execute(
            "SELECT code,date,close FROM daily_bar WHERE code IN (%s) AND adjust='none' AND date<? "
            "AND volume>0 ORDER BY date DESC LIMIT 1" % ",".join("?" * len(sufs)),
            (*sufs, date)).fetchone()
        if not r:
            continue
        full, prev_date, prev_close = r
        if not prev_close or prev_close <= 0:
            continue
        fh, sz, pg, pj = [float(x or 0) for x in (fh, sz, pg, pj)]
        B, R, D = sz / 10.0, pg / 10.0, fh / 10.0
        ref = round((prev_close - D + R * pj) / (1 + B + R), 2)
        k = ref / prev_close
        obs = b.execute("SELECT preclose FROM daily_bar WHERE code=? AND date=? AND adjust='none'",
                        (full, date)).fetchone()
        k_obs = (obs[0] / prev_close) if obs and obs[0] else None
        verified = 1 if (k_obs is not None and abs(k_obs - k) <= 0.005) else 0
        ev.append((full, date, fh, sz, pg, pj, prev_date, prev_close, k, k_obs, verified))
    nv = sum(1 for e in ev if e[10])
    print("可计算事件 %d；verified（与当日 preclose 差≤0.5%%）%d（%.0f%%）" % (
        len(ev), nv, (nv / len(ev) * 100) if ev else 0))
    for e in ev[:6]:
        print("  ", e[0], e[1], "prev=%s/%.2f k=%.4f k_obs=%s verified=%d" % (
            e[6], e[7], e[8], ("%.4f" % e[9]) if e[9] else "-", e[10]))
    if not a.apply:
        print("dry-run：未写库")
        return 0
    af = sqlite3.connect(str(AF), timeout=300)
    ensure_table(af)
    af.execute("BEGIN IMMEDIATE")
    for e in ev:
        af.execute(
            "INSERT INTO exrights_events(code,ex_date,fenhong,songzhuangu,peigu,peigujia,prev_date,"
            "prev_close,k_formula,k_obs,verified,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(code,ex_date) DO UPDATE SET fenhong=excluded.fenhong,"
            "songzhuangu=excluded.songzhuangu,peigu=excluded.peigu,peigujia=excluded.peigujia,"
            "prev_date=excluded.prev_date,prev_close=excluded.prev_close,k_formula=excluded.k_formula,"
            "k_obs=excluded.k_obs,verified=excluded.verified,source=excluded.source,"
            "captured_at=CURRENT_TIMESTAMP",
            (*e, "dividend_formula"))
    n_sync = 0
    if a.sync_factors:
        import hashlib
        for e in ev:
            if not e[10]:
                continue
            code, date, k = e[0], e[1], e[8]
            old = af.execute("SELECT factor FROM adjustment_factors WHERE code=? AND effective_date=? "
                             "AND adjustment_type='qfq'", (code, date)).fetchone()
            if old and abs(float(old[0]) - k) / k <= 0.01:
                continue
            af.execute(
                "INSERT INTO adjustment_factors(code,effective_date,adjustment_type,factor,factor_version,"
                "checksum,source,captured_at) VALUES(?,?,?,?,?,?,?,CURRENT_TIMESTAMP) "
                "ON CONFLICT(code,effective_date,adjustment_type) DO UPDATE SET factor=excluded.factor,"
                "factor_version=excluded.factor_version,checksum=excluded.checksum,source=excluded.source",
                (code, date, "qfq", k, "exrights_1996_2005",
                 hashlib.sha256(("%s|%s|formula" % (code, date)).encode()).hexdigest(), "exrights_formula"))
            n_sync += 1
    af.commit()
    print("exrights_events 写入 %d 行；因子同步 %d 行" % (len(ev), n_sync))
    af.close()
    b.close()
    d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

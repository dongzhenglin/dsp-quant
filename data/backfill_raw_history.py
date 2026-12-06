# -*- coding: utf-8 -*-
r"""data/backfill_raw_history.py — 补 2016 年前**不复权**日线（C 方案的 raw 前置）

═══ 为什么 ═══
`adjustment_factors.build_from_raw` 需要「不复权前收」才能按除权公式复算因子。
实测（2026-11-21）：`bars.db::daily_bar` 的 `adjust='none'` 在 **2016 年前只有 13 只**，
而 2016 年前有 qfq 的代码 **2,873 只 / 6,187,457 行** ⇒ 2016 前因子缺失的根因是 raw 缺口。

═══ 数据源选择（实测记录）═══
· **baostock**（adjustflag=3）：单票查询能通，但本会话实测**连 10 只都挂起**（无自带超时、
  且并发/重复登录会被踢）⇒ 只保留为 `--source baostock` 备选，默认不用。
· **akshare（东财历史行情）**：`stock_zh_a_hist(adjust="")` 一次拿全历史，实测
  000001.SZ 1991~2015 = **5,879 行 / 2.5s** ⇒ 选它作主源（串行 + 0.15s 间隔）。
· 腾讯 fqkline 只能回 320 根，**不够**（已排除）。

═══ 写入纪律 ═══
· `INSERT OR IGNORE` 写 `adjust='none'`（**绝不覆盖已有行**）；source=`eastmoney_raw_hist`；
· 只写 `none`，不动 `qfq/hfq`、不动 `bar_meta`；
· volume：东财「成交量」单位=**手** ⇒ ×100 转股（与库内 1:1）；
· preclose：东财不给，按 `close/(1+涨跌幅/100)` 反推（仅作参考列，因子公式只用 raw close）；
· 断点：`logs/raw_backfill_state.json`（done/failed），`--resume` 跳过已完成。

用法：
    python data/backfill_raw_history.py --list
    python data/backfill_raw_history.py --dry-run --limit 3
    python data/backfill_raw_history.py --resume --limit 100     # 分批跑
"""
from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR                      # noqa: E402

socket.setdefaulttimeout(30)

BARS = CACHE_DIR / "bars.db"
STATE = BASE / "logs" / "raw_backfill_state.json"
SINCE, UNTIL = "1990-01-01", "2016-01-01"
SOURCE = "eastmoney_raw_hist"


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def gap_codes(until=UNTIL):
    """2016 前有 qfq、但（区间内）没有 >=100 行 none 的代码"""
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=30)
    has_qfq = [r[0] for r in con.execute(
        "SELECT code FROM daily_bar WHERE adjust='qfq' AND date<? GROUP BY code", (until,))]
    have_none = {r[0] for r in con.execute(
        "SELECT code FROM daily_bar WHERE adjust='none' AND date<? GROUP BY code HAVING COUNT(*)>=100",
        (until,))}
    con.close()
    return [c for c in has_qfq if c not in have_none]


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"done": [], "failed": [], "updated": ""}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    st["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = Path(str(STATE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE)


def fetch_akshare(code, since, until):
    """东财全历史（不复权）→ bars 同构行；volume 手→股"""
    import akshare as ak
    sym = code.split(".")[0]
    df = ak.stock_zh_a_hist(symbol=sym, period="daily",
                            start_date=since.replace("-", ""), end_date=until.replace("-", ""),
                            adjust="")
    if df is None or len(df) == 0:
        return []
    cols = {str(c): c for c in df.columns}
    def col(*names):
        for n in names:
            if n in cols:
                return df[cols[n]].tolist()
        return [None] * len(df)
    dates = col("日期")
    o, h, l, c = col("开盘"), col("最高"), col("最低"), col("收盘")
    vol, amt, pct, turn = col("成交量"), col("成交额"), col("涨跌幅"), col("换手率")
    out = []
    prev_close = None
    for i in range(len(df)):
        d = str(dates[i])[:10]
        def num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None
        cl = num(c[i])
        if cl is None:
            continue
        p = num(pct[i])
        pre = (cl / (1 + p / 100.0)) if (p is not None and p > -99) else prev_close
        out.append((code, d, num(o[i]), num(h[i]), num(l[i]), cl,
                    round(pre, 4) if pre else None,
                    (num(vol[i]) * 100.0) if num(vol[i]) is not None else None,
                    num(amt[i]), num(turn[i]), p, None, "none", SOURCE))
        prev_close = cl
    return out


def main():
    ap = argparse.ArgumentParser(description="补 2016 年前不复权日线（东财主源）")
    ap.add_argument("--since", default=SINCE)
    ap.add_argument("--until", default=UNTIL)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--codes", default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--source", default="akshare", choices=("akshare", "baostock"))
    a = ap.parse_args()

    codes = [c.strip().upper() for c in a.codes.split(",")] if a.codes else gap_codes(a.until)
    if a.list:
        print(json.dumps({"gap_codes": len(codes), "since": a.since, "until": a.until,
                          "sample": codes[:10]}, ensure_ascii=False))
        return 0
    st = load_state() if a.resume else {"done": [], "failed": [], "updated": ""}
    done = set(st.get("done", []))
    codes = [c for c in codes if c not in done]
    if a.limit:
        codes = codes[:a.limit]
    if not codes:
        log("无待补代码（resume 已覆盖）")
        return 0
    log("目标：%d 只（%s ~ %s，不复权，源=%s）" % (len(codes), a.since, a.until, a.source))
    if a.dry_run:
        log("dry-run：示例 %s" % codes[:5])
        return 0

    if a.source == "baostock":
        import baostock as bs
        if bs.login().error_code != "0":
            log("[失败] baostock 登录失败")
            return 1

        def fetch(code):
            rs = bs.query_history_k_data_plus(
                ("%s.%s" % ({"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(code.split(".")[-1], "sh"),
                            code.split(".")[0])),
                "date,open,high,low,close,preclose,volume,amount,turn,pctChg",
                start_date=a.since, end_date=a.until, frequency="d", adjustflag="3")
            out = []
            while rs.error_code == "0" and rs.next():
                r = rs.get_row_data()
                if len(r) < 10 or not r[0]:
                    continue
                def num(x):
                    try:
                        return float(x)
                    except (TypeError, ValueError):
                        return None
                out.append((code, r[0], num(r[1]), num(r[2]), num(r[3]), num(r[4]),
                            num(r[5]), num(r[6]), num(r[7]), num(r[8]), num(r[9]),
                            None, "none", "baostock_raw_hist"))
            return out
    else:
        fetch = lambda code: fetch_akshare(code, a.since, a.until)   # noqa: E731

    con = sqlite3.connect(str(BARS), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")

    n_rows = 0
    t0 = time.time()
    try:
        for i, code in enumerate(codes, 1):
            try:
                rows = fetch(code)
                if rows:
                    con.executemany(
                        "INSERT OR IGNORE INTO daily_bar (code,date,open,high,low,close,preclose,"
                        "volume,amount,turn,pct_chg,is_st,adjust,source) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    n_rows += len(rows)
                done.add(code)
            except Exception as e:                       # noqa: BLE001
                st.setdefault("failed", []).append({"code": code, "err": str(e)[:120]})
                log("  [warn] %s 失败：%s" % (code, str(e)[:80]))
            if i % 20 == 0:
                con.commit()
                st["done"] = sorted(done)
                save_state(st)
                log("  … %d/%d（%d 行，%.0fs）" % (i, len(codes), n_rows, time.time() - t0))
            time.sleep(0.15)
        con.commit()
        st["done"] = sorted(done)
        save_state(st)
    finally:
        con.close()
        if a.source == "baostock":
            import baostock as bs
            bs.logout()
    log("✓ 完成：%d 只 / %d 行 / %.1fs（failed=%d）"
        % (len(done), n_rows, time.time() - t0, len(st.get("failed", []))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

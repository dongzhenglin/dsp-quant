# -*- coding: utf-8 -*-
r"""data/backfill_turn_gap.py — 修复 `daily_bar.qfq.turn`（换手率）成片缺失

═══ 背景（2026-11-24 实测）═══
`bars.db::daily_bar(adjust='qfq')` 的 `turn` 在 **2026-10-08 ~ 2026-11-13 全部为 NULL**、
2026-09-21/22/23/28 只有 31% —— 起因是日增量走腾讯快照（该通道不带 turn）。
后果不是"少一列"：60 日滚动类因子（`turn_mid_prox`）与 20 日 z 类（`sentiment`）
在最新截面**整列为 NaN** ⇒ 外部因子池 `daily_*.csv` 五强 rank 只剩 3/5 ⇒ 每日「管道落地验证」exit=1。

═══ 口径（不猜：只在可判定时补，且留台账）═══
换手率 = 成交量 / 流通股本 × 100。用**缺口两侧的基期**反推流通股本：
    f_pre  = volume(pre)  / (turn(pre)/100)
    f_post = volume(post) / (turn(post)/100)
两侧隐含股本相对差 ≤ --tol（默认 5%）才认为"股本未变"⇒ 用 f_pre 估算缺口日 turn；
否则**跳过该 code**（可能送转/增发），把 `turn` 继续留空（诚实缺口）。
只写 `turn IS NULL OR turn=0` 的行，**绝不覆盖已有值**；每行写 `turn_est_log` 台账（可审计/可回退）。

用法：
    python data/backfill_turn_gap.py --dry-run
    python data/backfill_turn_gap.py --apply
    python data/backfill_turn_gap.py --status
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR                      # noqa: E402

BARS = CACHE_DIR / "bars.db"
LEDGER = CACHE_DIR / "turn_estimate_log.db"
GAP_RATIO = 0.5          # 覆盖率 < 50% 视为缺口日
DEFAULT_TOL = 0.05


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def ledger_con():
    con = sqlite3.connect(str(LEDGER), timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS turn_est (
        code TEXT, date TEXT, turn REAL, fshare REAL, base_pre TEXT, base_post TEXT,
        method TEXT, tol REAL, ts TEXT, PRIMARY KEY (code, date))""")
    con.commit()
    return con


def gap_dates(con, since):
    rows = con.execute(
        "SELECT date, COUNT(*) n, SUM(CASE WHEN turn IS NOT NULL AND turn>0 THEN 1 ELSE 0 END) nn "
        "FROM daily_bar WHERE adjust='qfq' AND date>=? GROUP BY date ORDER BY date", (since,)).fetchall()
    return [(d, n, nn) for d, n, nn in rows if n and nn < n * GAP_RATIO]


def main():
    ap = argparse.ArgumentParser(description="补 turn 缺口（基期股本反推，留台账）")
    ap.add_argument("--since", default="2026-08-01")
    ap.add_argument("--tol", type=float, default=DEFAULT_TOL)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()

    if a.status:
        if LEDGER.exists():
            c = sqlite3.connect("file:%s?mode=ro" % LEDGER.as_posix(), uri=True)
            n, mn, mx = c.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM turn_est").fetchone()
            print(json.dumps({"ledger_rows": n, "min": mn, "max": mx}, ensure_ascii=False))
            c.close()
        else:
            print(json.dumps({"ledger_rows": 0}, ensure_ascii=False))
        return 0

    con = sqlite3.connect(str(BARS), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    gaps = gap_dates(con, a.since)
    if not gaps:
        log("无 turn 缺口日（最近 %s 起）" % a.since)
        return 0
    gap_set = [d for d, _, _ in gaps]
    log("缺口日 %d 个：%s ~ %s（%s）" % (len(gap_set), gap_set[0], gap_set[-1],
                                        ", ".join(gap_set[:6]) + ("…" if len(gap_set) > 6 else "")))
    first_gap, last_gap = gap_set[0], gap_set[-1]

    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE adjust='qfq' AND date BETWEEN ? AND ? "
        "AND volume>0", (first_gap, last_gap))]
    if a.limit:
        codes = codes[:a.limit]
    log("候选代码 %d 只" % len(codes))

    gcon = ledger_con()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_rows, n_codes, n_skip = 0, 0, 0
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        pre = con.execute(
            "SELECT date, turn, volume FROM daily_bar WHERE code=? AND adjust='qfq' AND date<? "
            "AND turn>0 AND volume>0 ORDER BY date DESC LIMIT 1", (code, first_gap)).fetchone()
        post = con.execute(
            "SELECT date, turn, volume FROM daily_bar WHERE code=? AND adjust='qfq' AND date>? "
            "AND turn>0 AND volume>0 ORDER BY date LIMIT 1", (code, last_gap)).fetchone()
        if not pre or not post:
            n_skip += 1
            continue
        f_pre = pre[2] / (pre[1] / 100.0)
        f_post = post[2] / (post[1] / 100.0)
        if f_pre <= 0 or abs(f_post / f_pre - 1.0) > a.tol:
            n_skip += 1                      # 股本变化（送转/增发）⇒ 不猜
            continue
        rows = con.execute(
            "SELECT date, volume FROM daily_bar WHERE code=? AND adjust='qfq' "
            "AND date BETWEEN ? AND ? AND (turn IS NULL OR turn=0) AND volume>0",
            (code, first_gap, last_gap)).fetchall()
        if not rows:
            continue
        todo = []
        for d, v in rows:
            if d not in gap_set:
                continue
            todo.append((round(v / f_pre * 100.0, 4), code, d))
        if not todo:
            continue
        n_codes += 1
        n_rows += len(todo)
        if a.apply:
            con.executemany(
                "UPDATE daily_bar SET turn=? WHERE code=? AND date=? AND adjust='qfq' "
                "AND (turn IS NULL OR turn=0)", todo)
            gcon.executemany(
                "INSERT OR REPLACE INTO turn_est (code,date,turn,fshare,base_pre,base_post,"
                "method,tol,ts) VALUES (?,?,?,?,?,?,?,?,?)",
                [(c, d, t, f_pre, pre[0], post[0], "fshare_est", a.tol, now) for t, c, d in todo])
        if i % 200 == 0:
            if a.apply:
                con.commit()
                gcon.commit()
            log("  … %d/%d（%d 只 / %d 行，跳过 %d，%.0fs）"
                % (i, len(codes), n_codes, n_rows, n_skip, time.time() - t0))
    if a.apply:
        con.commit()
        gcon.commit()
    log("✓ %s：%d 只 / %d 行（跳过 %d 只：股本变化或无基期）%.1fs"
        % ("已写入" if a.apply else "dry-run", n_codes, n_rows, n_skip, time.time() - t0))
    # 复核
    for d in gap_set[-5:]:
        n, nn = con.execute(
            "SELECT COUNT(*), SUM(CASE WHEN turn>0 THEN 1 ELSE 0 END) FROM daily_bar "
            "WHERE date=? AND adjust='qfq'", (d,)).fetchone()
        log("  复核 %s：turn 覆盖 %d/%d" % (d, nn or 0, n))
    con.close()
    gcon.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

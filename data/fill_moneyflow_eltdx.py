# -*- coding: utf-8 -*-
r"""data/fill_moneyflow_eltdx.py — 用 eltdx（通达信在线 0x0ffc）补 `moneyflow.db::moneyflow_daily` 的缺行

═══ 为什么（2026-11-26）═══
P11（新浪 MoneyFlow）与东财 push2his 本机 IP 双双击穿（连续 60 只失败熔断），
导致 `moneyflow_daily` 的 **2026-11-26 只有 3,253/5,560 只**（前几日 5,56x）。
矩阵按「当天有没有行」判，所以仍是 fresh —— **per-code 缺口被藏住了**。

eltdx `money_flow.daily()`（0x0ffc）返回最近若干日的主力/超大/大/中/小净额与占比，
可把缺的代码补上；**只补缺行**（`INSERT OR IGNORE`），绝不覆盖新浪/东财行；来源标 `eltdx_moneyflow`。

口径（实测 600519：main_net 425,007,985 / amount 8,223,838,720 = 5.168% ⇒ **比率为百分数，入库 ÷100**）：
    main_net    = main_net
    xlarge_net  = main_super_large_net
    large_net   = main_large_net
    mid_net     = main_medium_net
    small_net   = main_small_net
    main_ratio  = main_ratio / 100   （与 sina/东财分支的「小数」口径一致）
    close/pct   = 从 bars.db 当日行取（没有则 NULL，不猜）

用法：
    python data/fill_moneyflow_eltdx.py --dry-run
    python data/fill_moneyflow_eltdx.py --date 2026-11-26
    python data/fill_moneyflow_eltdx.py            # 默认=bars.db qfq 最新交易日
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
DS = Path(r"D:\DEEPSEEK\数据源软件")
sys.path.insert(0, str(DS))
sys.path.insert(0, str(DS / "vendor_libs"))
os.environ.setdefault("ELTDX_DATA_DIR", str(DS / "state" / "eltdx"))

from data.cache import CACHE_DIR                      # noqa: E402

MF = CACHE_DIR / "moneyflow.db"
BARS = CACHE_DIR / "bars.db"
BATCH = 64
SOURCE = "eltdx_moneyflow"


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def full_code(code6: str) -> str:
    c = code6.zfill(6)
    return ("sh" if c[0] == "6" else ("sz" if c[0] in ("0", "3") else "bj")) + c


def main():
    ap = argparse.ArgumentParser(description="eltdx 补 moneyflow 缺行")
    ap.add_argument("--date", default=None)
    ap.add_argument("--days", type=int, default=1, help="从 target 往前补几天（默认 1）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()

    b = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=60)
    target = a.date or b.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    # 当日有行情的代码（qfq 或 none），且北交所也纳入
    bars = {r[0]: (r[1], r[2]) for r in b.execute(
        "SELECT code, close, pct_chg FROM daily_bar WHERE date=? AND adjust='qfq'", (target,))}
    b.close()
    if not bars:
        log("bars.db 无 %s 行情，退出" % target)
        return 1

    con = sqlite3.connect(str(MF), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    have = {r[0] for r in con.execute("SELECT code FROM moneyflow_daily WHERE date=?", (target,))}
    missing = [c for c in bars if c not in have]
    if a.limit:
        missing = missing[:a.limit]
    log("target=%s 有行情 %d / 已有资金流 %d / 缺 %d 只" % (target, len(bars), len(have), len(missing)))
    if not missing:
        return 0
    if a.dry_run:
        log("dry-run：示例 %s" % missing[:5])
        return 0

    from eltdx import TdxClient
    n_ins, n_empty, errs = 0, 0, []
    t0 = time.time()
    try:
        with TdxClient(timeout=20.0) as client:
            for i in range(0, len(missing), BATCH):
                chunk = missing[i:i + BATCH]
                try:
                    res = client.money_flow.daily([full_code(c.split(".")[0]) for c in chunk],
                                                  batch_size=32)
                except Exception as e:                       # noqa: BLE001
                    errs.append(str(e)[:80])
                    continue
                rows = []
                for blk in res.blocks:
                    code = "%s.%s" % (blk.code.zfill(6),
                                      "SH" if blk.exchange == "sh" else
                                      ("SZ" if blk.exchange == "sz" else "BJ"))
                    hit = [r for r in blk.records if r.date and r.date.strftime("%Y-%m-%d") == target]
                    if not hit:
                        n_empty += 1
                        continue
                    r = hit[0]
                    close, pct = bars.get(code, (None, None))
                    rows.append((target, code, float(r.main_net), float(r.main_small_net),
                                 float(r.main_medium_net), float(r.main_large_net),
                                 float(r.main_super_large_net),
                                 float(r.main_ratio) / 100.0, close, pct, SOURCE,
                                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                if rows:
                    cur = con.executemany(
                        "INSERT OR IGNORE INTO moneyflow_daily (date, code, main_net, small_net, "
                        "mid_net, large_net, xlarge_net, main_ratio, close, pct, source, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    n_ins += max(cur.rowcount, 0)
                if i % (BATCH * 8) == 0:
                    con.commit()
                    log("  … %d/%d（写入 %d，空 %d，%.0fs）"
                        % (min(i + BATCH, len(missing)), len(missing), n_ins, n_empty, time.time() - t0))
            con.commit()
    finally:
        con.close()
    log("✓ 完成：目标 %d 只 / 写入 %d 行 / 无数据 %d 只（%.1fs，批次失败 %d）"
        % (len(missing), n_ins, n_empty, time.time() - t0, len(errs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

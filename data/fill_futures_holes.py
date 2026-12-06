# -*- coding: utf-8 -*-
r"""data/fill_futures_holes.py — 只补"整日无行"的交易日（期货/期权）。

背景（2026-10-04 实测）：`fetch_futures_official.py` 全历史跑完后，用官方交易日历逐日比对发现
库内仍有 **211 个交易日整日无行**（futures_bars）/ 207 天（option_bars），且**高度集中**：
2018 年 140 天、2022 年 67 天（其余 4 天散在 2004/2007/2008/2009）。
抽查 `--start 2018-06-07 --end 2018-06-08` ⇒ **当天就能取到 349+238 行** ⇒
说明这些洞是**长回补过程中的瞬时失败**（超时/连接），不是上游没有。

本驱动把缺失日**归并成连续区间**后逐段重取（幂等 `INSERT OR REPLACE`），
避免按年整段重跑浪费（2018 整年 ~145 天里绝大多数已有数据）。

用法：
    python data/fill_futures_holes.py --status
    python data/fill_futures_holes.py --dry-run
    python data/fill_futures_holes.py            # 补全部"整日无行"的日子
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "futures.db"
WRITER = BASE / "data" / "fetch_futures_official.py"
CACHE = BASE / "data" / "cache"


def _py() -> str:
    for c in (BASE / ".venv" / "Scripts" / "python.exe", BASE / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def trading_days() -> list[str]:
    con = sqlite3.connect("file:%s?mode=ro" % (CACHE / "sector.db").as_posix(), uri=True, timeout=60)
    try:
        rows = [str(r[0]).replace("-", "")[:8] for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 ORDER BY date")]
    finally:
        con.close()
    return rows


def holes() -> list[str]:
    """futures_bars 与 option_bars 的"整日无行"并集（以 futures_bars 的窗口为界）。"""
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        f = {str(r[0]).replace("-", "")[:8] for r in con.execute("SELECT DISTINCT trade_date FROM futures_bars")}
        o = {str(r[0]).replace("-", "")[:8] for r in con.execute("SELECT DISTINCT trade_date FROM option_bars")}
        mn = min(f) if f else "00000000"
        mx = max(f) if f else "99999999"
    finally:
        con.close()
    miss = set()
    for d in trading_days():
        if mn <= d <= mx and d not in f:
            miss.add(d)
    # 期权只在其自身窗口内有意义
    if o:
        omn, omx = min(o), max(o)
        for d in trading_days():
            if omn <= d <= omx and d not in o:
                miss.add(d)
    return sorted(miss)


def runs(days: list[str]) -> list[tuple[str, str]]:
    """把日期列表归并成连续区间（按列表相邻性，允许少量多取）。"""
    out: list[tuple[str, str]] = []
    for d in days:
        if out and int(d) - int(out[-1][1]) <= 100:      # 粗略相邻（同日/次日/周末跨度）
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="只补期货/期权整日无行的交易日")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    h = holes()
    rs = runs(h)
    print(f"[现状] 整日无行 {len(h)} 天；归并成 {len(rs)} 个区间")
    for a, b in rs[:20]:
        print(f"   {a} ~ {b}")
    if len(rs) > 20:
        print(f"   … 共 {len(rs)} 段")
    if args.status or args.dry_run:
        return 0
    if not h:
        print("没有整日无行的日子")
        return 0

    py = _py()
    t0 = time.time()
    for i, (a, b) in enumerate(rs, 1):
        sa = f"{a[:4]}-{a[4:6]}-{a[6:]}"
        sb = f"{b[:4]}-{b[4:6]}-{b[6:]}"
        print(f"\n[{i}/{len(rs)}] {sa} ~ {sb}", flush=True)
        try:
            p = subprocess.run([py, "-X", "utf8", str(WRITER), "--start", sa, "--end", sb],
                               cwd=str(BASE), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=4 * 3600)
            for ln in ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-3:]:
                print("   ", ln[:170], flush=True)
        except subprocess.TimeoutExpired:
            print("   [FAIL] 超时", flush=True)
    print(f"\n[耗时] {time.time()-t0:.0f}s")
    print(f"[剩余] 仍整日无行 {len(holes())} 天")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

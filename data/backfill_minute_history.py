# -*- coding: utf-8 -*-
"""data/backfill_minute_history.py — 从**本地供应商年度 zip** 回补分钟历史（★2026-10-02）。

背景（审计 + 独立调查实测）：
  · `minute.db` 是**滚动缓存**：`minute_1m` 只有 **26 天**、`minute_5m` **107 天**，都从 2024-01-02 起；
  · 但本地 `data/minute/download/{1m,5m}_price_zip/YYYY.zip`（2020~2026 各 7 个包）里是
    **逐日 parquet**（`YYYYMMDD.parquet`），合计约 **1,625 个交易日**，列名与 source 与 minute.db **完全同口径**
    （`code/trade_time/open/high/low/close/volume/amount/source`，source=`mootdx_fenshi_prev[_agg5m]`）；
  · 表有 `PRIMARY KEY(code, trade_time)` → `INSERT OR REPLACE` **幂等**（可续跑、可重复执行）。
  ⇒ 因此**不需要联网**就能把分钟历史从 2024 前推到 **2020-01-02**（供应商历史下限），
     并顺带补齐 2024-2026 里那些缺的交易日。

样本边界（必须如实说明）：2020-2023 的包是**窄样本**（实测 2020-01-02 仅 257 只、2023-01-03 293 只），
2024-2026 较宽（文档载约 1,800-2,070 只）。脚本会在报告里给出**每年的日数/股票数**，
不要把它当成"全市场分钟历史"。

用法：
    python data/backfill_minute_history.py --dry-run              # 只报计划与现状
    python data/backfill_minute_history.py --freq 1m --years 2020-2023
    python data/backfill_minute_history.py                        # 全部（1m+5m，2020-2026，后台跑）
    python data/backfill_minute_history.py --status
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import time
import zipfile
from pathlib import Path

import pandas as pd
# ★★R51 修复：仓根必须在**任何 data.*/factors.* 等包导入之前**上 sys.path。
#   本文件原以『from data.xxx import …』开头 ⇒ 以**脚本方式**运行（计划任务 / daily_pipeline / 数据源软件 runner 都是这么调的）时
#   sys.path[0] 是脚本所在目录（data/ 等），import data 失败 ⇒ 实测 ModuleNotFoundError: No module named 'data'
#   ⇒ 该脚本**作为脚本完全不可用**（作为包被 import 时却正常，所以一直没被发现）。引导上移后两者皆可。
import sys as _sys
import os as _os
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent          # 仓根（本文件在 data/、factors/、risk/ 之下）
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R31：只读连接统一入口（WAL 安全）

BASE = Path(__file__).resolve().parent.parent
ZIP_DIR = {"1m": BASE / "data" / "minute" / "download" / "1m_price_zip",
           "5m": BASE / "data" / "minute" / "download" / "5m_price_zip"}
DB = BASE / "data" / "cache" / "minute.db"
TABLE = {"1m": "minute_1m", "5m": "minute_5m"}
COLS = ("code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source")


def _ro():
    # ★对可能正在被写入的库不要用 immutable=1（会 torn read）
    return sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=120)


def cov(freq: str) -> dict:
    tb = TABLE[freq]
    con = _ro()
    try:
        n, mn, mx = con.execute("SELECT COUNT(*), MIN(trade_time), MAX(trade_time) FROM %s" % tb).fetchone()
        days = con.execute("SELECT COUNT(DISTINCT substr(trade_time,1,10)) FROM %s" % tb).fetchone()[0]
        codes = con.execute("SELECT COUNT(DISTINCT code) FROM %s" % tb).fetchone()[0]
        return {"rows": n, "days": days, "codes": codes, "min": str(mn)[:16], "max": str(mx)[:16]}
    finally:
        con.close()


def have_days(freq: str) -> set:
    con = _ro()
    try:
        return {r[0] for r in con.execute(
            "SELECT DISTINCT replace(substr(trade_time,1,10),'-','') FROM %s" % TABLE[freq])}
    finally:
        con.close()


def list_zip_days(freq: str, years: list) -> list:
    """返回 [(年, 日期字符串, zip 路径)]（按日期排序）。"""
    out = []
    for y in years:
        zp = ZIP_DIR[freq] / ("%d.zip" % y)
        if not zp.exists():
            continue
        with zipfile.ZipFile(zp) as z:
            for nm in z.namelist():
                if nm.endswith(".parquet"):
                    out.append((y, nm[:-8], zp))
    return sorted(out, key=lambda t: t[1])


def insert_day(zp: Path, name: str, freq: str) -> tuple:
    with zipfile.ZipFile(zp) as z:
        df = pd.read_parquet(io.BytesIO(z.read(name)))
    missing = [c for c in COLS if c not in df.columns]
    if missing:
        raise RuntimeError("parquet 缺列 %s（期望同 minute.db 口径）" % missing)
    df = df[list(COLS)]
    con = _connect_ro(DB, timeout=300)
    try:
        con.execute("PRAGMA busy_timeout=300000")
        con.executemany(
            "INSERT OR REPLACE INTO %s (%s) VALUES (%s)" % (TABLE[freq], ",".join(COLS),
                                                            ",".join("?" * len(COLS))),
            df.itertuples(index=False, name=None))
        con.commit()
    finally:
        con.close()
    return len(df), int(df["code"].nunique())


def db_codes_per_day(freq: str) -> dict:
    """库里每天的主体数（用于识别"该日存在但极窄"的情况）。"""
    con = _ro()
    try:
        rows = con.execute(
            "SELECT replace(substr(trade_time,1,10),'-','') d, COUNT(DISTINCT code) FROM %s "
            "GROUP BY d" % TABLE[freq]).fetchall()
        return {d: n for d, n in rows}
    finally:
        con.close()


def zip_codes_per_day(zp: Path, name: str) -> int:
    """只读 zip 内该日 parquet 的 code 列 → 该日 zip 的主体数（快）。"""
    with zipfile.ZipFile(zp) as z:
        df = pd.read_parquet(io.BytesIO(z.read(name)), columns=["code"])
    return int(df["code"].nunique())


def main() -> int:
    ap = argparse.ArgumentParser(description="本地年度 zip → minute.db 历史回补")
    ap.add_argument("--freq", default="1m,5m")
    ap.add_argument("--years", default="2020-2026")
    ap.add_argument("--limit-days", type=int, default=0, help="每个频率最多处理多少天（冒烟）")
    ap.add_argument("--refill-narrow", action="store_true",
                    help="★重灌「已有但比 zip 窄」的日期：逐日比较库内主体数 vs zip 主体数，库内更少就重灌。"
                         "默认的 todo 只看该日是否存在，会让像 2026-09-04 这种库里只有 10 只、"
                         "zip 有 2,027 只的日子永远停在窄样本")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    y0, _, y1 = args.years.partition("-")
    years = list(range(int(y0), int(y1 or y0) + 1))
    freqs = [f.strip() for f in args.freq.split(",") if f.strip()]

    before = {f: cov(f) for f in freqs}
    for f in freqs:
        print("[现状 %s] %s" % (f, json.dumps(before[f], ensure_ascii=False)))
    if args.status:
        return 0

    plans = {}
    for f in freqs:
        have = have_days(f)
        all_days = list_zip_days(f, years)
        todo = [(y, d, zp) for y, d, zp in all_days if d not in have]
        if args.refill_narrow:
            # ★逐日比较主体数：库内该日比 zip 窄 → 也纳入重灌（否则"该日已存在"会掩盖窄日）
            db_n = db_codes_per_day(f)
            narrow = []
            for y, d, zp in all_days:
                if d in have:
                    try:
                        zn = zip_codes_per_day(zp, d + ".parquet")
                    except Exception:                                 # noqa: BLE001
                        continue
                    if zn > db_n.get(d, 0):
                        narrow.append((y, d, zp))
            print("[窄日 %s] 库内比 zip 窄的日期 %d 天（将重灌）" % (f, len(narrow)))
            todo = todo + narrow
        plans[f] = todo
        print("[计划 %s] zip 共 %d 天（%s~%s），库内已有 %d 天，待处理 %d 天"
              % (f, len(all_days), years[0], years[-1], len(have), len(todo)))
    if args.dry_run:
        return 0

    for f in freqs:
        todo = plans[f]
        if args.limit_days:
            todo = todo[:args.limit_days]
        if not todo:
            continue
        t0 = time.time()
        ok = rows = 0
        per_year: dict = {}
        for i, (y, d, zp) in enumerate(todo, 1):
            try:
                n, nc = insert_day(zp, d + ".parquet", f)
                rows += n
                ok += 1
                yy = per_year.setdefault(str(y), {"days": 0, "rows": 0, "codes_max": 0})
                yy["days"] += 1
                yy["rows"] += n
                yy["codes_max"] = max(yy["codes_max"], nc)
            except Exception as e:                                    # noqa: BLE001
                print("  [失败] %s %s: %s: %s" % (f, d, type(e).__name__, str(e)[:100]), flush=True)
            if i % 25 == 0 or i == len(todo):
                el = time.time() - t0
                print("[%s %d/%d] 成功 %d 天 / %d 行；已用 %.1f 分钟，预计还需 %.1f 分钟"
                      % (f, i, len(todo), ok, rows, el / 60, (len(todo) - i) * (el / i) / 60), flush=True)
        print("[%s 年度明细] %s" % (f, json.dumps(per_year, ensure_ascii=False)))

    for f in freqs:
        print("[补全后 %s] %s" % (f, json.dumps(cov(f), ensure_ascii=False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

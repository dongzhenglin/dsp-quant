# -*- coding: utf-8 -*-
r"""data/refresh_gbbq_eltdx.py — 用 eltdx（通达信在线 7615/7709）刷新 `gbbq.db::gbbq`

═══ 为什么（2026-11-26）═══
`gbbq.db` 的 `MAX(date)=20261015`，而矩阵里 `gbbq_ext` 因此 **stale 42 天 + 30 个缺口日**。
原维护器 `data/load_tdx_gbbq.py` 只能读**本地 TDX 文件**（默认 `C:\new_tdx\...\gbbq`），
本机该目录已不存在、TDX 官网也没有稳定直链 ⇒ 原通道断。

**本脚本改用「数据源软件」的 eltdx `corporate.capital_changes`（1990 年起权息/股本变迁，在线）**：
返回记录与 TDX gbbq 同源同义（category 语义、c1..c4 字段一一对应），可**直接 upsert** 进 gbbq.db。

字段映射（与 `load_tdx_gbbq.py` 的 CATEGORY 完全一致）：
    category=1：c1=每10股派现(元) c2=配股价 c3=每10股送转(股) c4=每10股配股(股)
    其余：      c1=前流通盘 c2=前总股本 c3=后流通盘 c4=后总股本

用法：
    python data/refresh_gbbq_eltdx.py --dry-run        # 只统计
    python data/refresh_gbbq_eltdx.py                  # upsert（幂等）
    python data/refresh_gbbq_eltdx.py --status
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

DB = CACHE_DIR / "gbbq.db"
SOURCE = "eltdx:gbbq"
BATCH = 128
CAT = {1: "除权除息", 2: "送配股上市", 3: "非流通股上市", 4: "未知股本变动", 5: "股本变化",
       6: "增发新股", 7: "股份回购", 8: "增发新股上市", 9: "转配股上市", 10: "可转债上市",
       11: "扩缩股", 12: "非流通股缩股", 13: "送认购权证", 14: "送认沽权证"}


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def full_code(code6: str) -> str:
    c = code6.zfill(6)
    if c[0] == "6":
        return "sh" + c
    if c[0] in ("0", "3"):
        return "sz" + c
    return "bj" + c


def main():
    ap = argparse.ArgumentParser(description="eltdx 刷新 gbbq（权息/股本变迁）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--codes", default=None, help="逗号分隔 6 位代码（调试用）")
    ap.add_argument("--include-future", action="store_true",
                    help="保留未来已公告事件日（默认丢弃，防 PIT 前视；同 data/build_dividend_mootdx.py 口径）")
    a = ap.parse_args()

    if a.status:
        c = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True)
        n, mn, mx = c.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM gbbq").fetchone()
        print(json.dumps({"rows": n, "min": mn, "max": mx,
                          "codes": c.execute("SELECT COUNT(DISTINCT code) FROM gbbq").fetchone()[0]},
                         ensure_ascii=False))
        c.close()
        return 0

    if a.codes:
        codes = [x.strip().zfill(6) for x in a.codes.split(",")]
    else:
        c = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True)
        codes = [r[0] for r in c.execute("SELECT DISTINCT code FROM gbbq ORDER BY code")]
        c.close()
        sb = CACHE_DIR / "stock_basic.db"
        if sb.exists():
            try:
                s = sqlite3.connect("file:%s?mode=ro" % sb.as_posix(), uri=True)
                codes += [r[0].split(".")[0] for r in s.execute(
                    "SELECT code FROM stock_basic ORDER BY code")]
                s.close()
            except Exception:
                pass
            codes = sorted(set(codes))
    if a.limit:
        codes = codes[:a.limit]
    log("目标 %d 只（batch=%d）" % (len(codes), BATCH))

    from eltdx import TdxClient
    con = None if a.dry_run else sqlite3.connect(str(DB), timeout=180)
    if con:
        con.execute("PRAGMA busy_timeout=180000")
        con.execute("PRAGMA journal_mode=WAL")
    today8 = int(datetime.now().strftime("%Y%m%d"))
    n_rows, n_new, n_codes, errs = 0, 0, 0, []
    n_future = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.time()
    try:
        with TdxClient(timeout=20.0) as client:
            for i in range(0, len(codes), BATCH):
                chunk = [full_code(c) for c in codes[i:i + BATCH]]
                try:
                    res = client.corporate.capital_changes(chunk, batch_size=64)
                except Exception as e:                       # noqa: BLE001
                    errs.append(str(e)[:80])
                    log("  [warn] 批次失败 %s：%s" % (codes[i], str(e)[:80]))
                    continue
                for blk in res.blocks:
                    code6 = blk.code.zfill(6)
                    mk = 1 if code6[0] == "6" else (0 if code6[0] in ("0", "3") else 2)
                    n_codes += 1
                    rows = []
                    for r in blk.records:
                        if r.date is None:
                            continue
                        d8 = int(r.date.strftime("%Y%m%d"))
                        if d8 > today8 and not a.include_future:
                            n_future += 1
                            continue
                        rows.append((code6, d8, int(r.category_raw), mk,
                                     float(r.c1_value), float(r.c2_value),
                                     float(r.c3_value), float(r.c4_value)))
                    n_rows += len(rows)
                    if rows and con:
                        cur = con.executemany(
                            "INSERT OR IGNORE INTO gbbq (code, date, category, market, fh_qltp, "
                            "pgj_qzgb, sg_hltp, pg_hzgb, source, loaded_at) "
                            "VALUES (?,?,?,?,?,?,?,?, '%s', ?)" % SOURCE,
                            [r + (now,) for r in rows])
                        n_new += max(cur.rowcount, 0)
                    if i % 1024 < BATCH:
                        if con:
                            con.commit()
                        log("  … %d/%d 只（记录 %d，写入 %d，%.0fs）"
                            % (min(i + BATCH, len(codes)), len(codes), n_rows, n_new,
                               time.time() - t0))
            if con:
                con.commit()
    finally:
        if con:
            con.close()
    log("✓ 完成：扫描 %d 只 / 记录 %d / 新增 %d（%.1fs，批次失败 %d，丢弃未来 %d 行）"
        % (n_codes, n_rows, n_new, time.time() - t0, len(errs), n_future))
    if errs:
        log("  错误样本：%s" % "; ".join(errs[:3]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

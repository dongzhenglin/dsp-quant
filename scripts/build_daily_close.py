# -*- coding: utf-8 -*-
"""scripts/build_daily_close.py — 生成 output/daily_close.parquet（宽表：date × code 收盘）。

背景
----
`data/sector_research.py`（板块研究台）所有分析都走 `_daily() = pd.read_parquet(output/daily_close.parquet)`，
但**全仓库（含发布包）没有任何生产者** → 文件永远缺失 → 板块分析必然报错
（与 output/harness_state.json 同类问题）。

本脚本从 `data/cache/bars.db` 的 `daily_bar`（adjust='qfq'）透视生成宽表：
  索引 = 交易日（DatetimeIndex，升序）
  列   = 带后缀代码（600519.SH / 000001.SZ），与 stock_basic/sector_pool 的 key 形态一致
  值   = 收盘价（float32，省内存）

用法
----
  .venv\\Scripts\\python.exe scripts/build_daily_close.py            # 全历史（推荐）
  .venv\\Scripts\\python.exe scripts/build_daily_close.py --since 2019-01-01
  .venv\\Scripts\\python.exe scripts/build_daily_close.py --force    # 忽略新鲜度判断，强制重建
"""
import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 拒绝 immutable、
#   回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ bars.db 有未 checkpoint 的 WAL 时
#   **静默少读已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；证据 fixes_D.md §D1）；
#   而本脚本产出的 output/daily_close.parquet 是全仓板块分析的收盘价底座 ⇒ 少读最新交易日
#   会让下游算错。原 :60 硬写 immutable ⇒ 改 connect_ro。
from data.ro_connect import connect_ro

BARS = BASE / "data" / "cache" / "bars.db"
OUT = BASE / "output" / "daily_close.parquet"


def _log(m):
    print("[daily_close] " + str(m), flush=True)


def _fresh() -> bool:
    """产物比 bars.db 新即视为新鲜（bars 数据更新后自动重建）。"""
    try:
        return OUT.exists() and OUT.stat().st_mtime >= BARS.stat().st_mtime
    except Exception:
        return False


def build(since=None, force=False, chunksize=4_000_000):
    if not BARS.exists():
        _log("bars.db 不存在：%s" % BARS)
        return None
    if not force and _fresh():
        _log("已是最新（%s），跳过" % OUT)
        return OUT

    t0 = time.time()
    sql = "SELECT date, code, close FROM daily_bar WHERE adjust='qfq'"
    args = ()
    if since:
        sql += " AND date>=?"
        args = (str(since),)
    con = connect_ro(BARS, timeout=10)      # ★D1/B1：见文件头（bars.db WAL 库）
    try:
        parts = []
        total = 0
        for ch in pd.read_sql(sql, con, params=args, chunksize=int(chunksize)):
            ch["code"] = ch["code"].astype(str)
            ch["close"] = pd.to_numeric(ch["close"], errors="coerce").astype("float32")
            ch = ch[ch["code"].str.len() >= 6]
            parts.append(ch)
            total += len(ch)
            _log("  读取 %d 行…" % total)
    finally:
        con.close()
    if not parts:
        _log("daily_bar 无 qfq 数据")
        return None

    df = pd.concat(parts, ignore_index=True)
    del parts
    _log("透视 %d 行 …" % len(df))
    piv = df.pivot(index="date", columns="code", values="close")
    del df
    piv.index = pd.to_datetime(piv.index, errors="coerce")
    piv = piv[piv.index.notna()].sort_index()
    piv.columns.name = None
    piv.index.name = "date"
    _log("矩阵 %d 交易日 × %d 只" % (piv.shape[0], piv.shape[1]))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".parquet.tmp")
    piv.to_parquet(tmp)
    os.replace(str(tmp), str(OUT))
    _log("完成 %.1fs → %s（%.1f MB）" % (time.time() - t0, OUT, OUT.stat().st_size / 1e6))
    return OUT


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成 output/daily_close.parquet（date × code 收盘宽表）")
    ap.add_argument("--since", default=None, help="起始日 YYYY-MM-DD（默认全历史）")
    ap.add_argument("--force", action="store_true", help="忽略新鲜度判断强制重建")
    a = ap.parse_args(argv)
    return 0 if build(since=a.since, force=a.force) else 2


if __name__ == "__main__":
    raise SystemExit(main())

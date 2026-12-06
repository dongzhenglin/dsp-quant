# -*- coding: utf-8 -*-
"""tools/ingest_tdx_vipdoc.py — 把通达信客户端下载的分钟数据（.lc1/.lc5）灌进 minute.db。

## 为什么用它

用户已用「通达信」客户端下载了 2026-09-15~2026-11-27 的 1/5 分钟数据，落在
`C:\\new_tdx64\\vipdoc\\{sh,sz,bj}\\{minline,fzline}\\*.lc1|.lc5`（9,620 个文件）。
这是本机**唯一自带成交额的历史分钟源**（记录里的 `amount` 是真实成交额，元）。

## 格式（32 字节/条，小端）

    <HHfffffII> = 日期编码 dd, 分钟数 tm, open, high, low, close, amount, volume, 保留

★日期解码的坑：`day = rem % 100`（rem = dd % 2048），**不是 `dd % 100`**。
  `datatool.parse_min_file` 就错在这里：对 2026-09-15（dd=45971）会算出 71 日 → 整条丢光。
实测口径：volume＝**股**、amount＝**元**（600519：74,500 股 × ~1281 元 ≈ 95,235,592 元 ✓）。

## 入库策略（两段式，避免 5,300 万行逐行 upsert 的 60 分钟）

1. 全量解析 → 落到临时库 `_tdx_stage.db`（无索引，200k/批）；
2. `INSERT OR IGNORE` 补缺失行（140k 行/s），再 `UPDATE ... WHERE amount IS NULL` 用 staging
   把**已有行的空成交额**填上（不删除、不覆盖已有非空值 ⇒ 不会丢代码、不会打架）。

用法：
    <py> -B -X utf8 tools/ingest_tdx_vipdoc.py --freq 1m --apply
    <py> -B -X utf8 tools/ingest_tdx_vipdoc.py --freq both --apply
    <py> -B -X utf8 tools/ingest_tdx_vipdoc.py --freq 1m --scan-only
"""
from __future__ import annotations

import argparse
import sqlite3
import struct
import sys
import time
from pathlib import Path
from typing import Iterator, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
MINUTE_DB = ROOT / "data" / "cache" / "minute.db"
STAGE_DB = ROOT / "data" / "cache" / "_tdx_stage.db"
DEFAULT_ROOT = Path(r"C:\new_tdx64\vipdoc")

MARKETS = {"sh": "SH", "sz": "SZ", "bj": "BJ"}
FREQ_CFG = {"1m": ("minline", ".lc1", "minute_1m"), "5m": ("fzline", ".lc5", "minute_5m")}

_REC = struct.Struct("<HHfffffII")


def parse_lc(path: Path) -> List[Tuple[str, float, float, float, float, float, float]]:
    raw = path.read_bytes()
    if len(raw) % 32:
        return []
    out = []
    for off in range(0, len(raw), 32):
        dd, tm, o, h, l, c, amount, volume, _ = _REC.unpack_from(raw, off)
        year = dd // 2048 + 2004
        rem = dd % 2048
        month, day = rem // 100, rem % 100
        hh, mm = tm // 60, tm % 60
        if not (2004 <= year <= 2099) or not (1 <= month <= 12) or not (1 <= day <= 31):
            continue
        if hh > 23 or mm > 59:
            continue
        out.append((f"{year:04d}-{month:02d}-{day:02d} {hh:02d}:{mm:02d}:00",
                    o, h, l, c, float(volume), float(amount)))
    return out


def files_of(root: Path, freq: str) -> List[Tuple[Path, str]]:
    sub, ext, _ = FREQ_CFG[freq]
    out = []
    for mk in MARKETS:
        d = root / mk / sub
        if d.is_dir():
            out.extend((p, mk) for p in sorted(d.glob(f"*{ext}")))
    return out


def build_stage(root: Path, freq: str, since: str, until: str, limit_files: int = 0) -> int:
    """解析全部文件 → 临时库。返回行数。"""
    if STAGE_DB.exists():
        STAGE_DB.unlink()
    con = sqlite3.connect(STAGE_DB)
    con.execute("PRAGMA synchronous=OFF")
    con.execute("CREATE TABLE st (code TEXT, trade_time TEXT, open REAL, high REAL, low REAL, "
                "close REAL, volume REAL, amount REAL)")
    fs = files_of(root, freq)
    if limit_files:
        fs = fs[:limit_files]
    buf: List[Tuple] = []
    n = 0
    prev_len = 0
    t0 = time.time()
    for i, (p, mk) in enumerate(fs, 1):
        code = f"{p.stem[-6:]}.{MARKETS[mk]}"
        recs = parse_lc(p)
        for ts, o, h, l, c, vol, amt in recs:
            day = ts[:10]
            if since and day < since:
                continue
            if until and day > until:
                continue
            buf.append((code, ts, o, h, l, c, vol, amt))
        n += len(buf) - prev_len
        prev_len = len(buf)
        if len(buf) >= 200000:
            con.executemany("INSERT INTO st VALUES (?,?,?,?,?,?,?,?)", buf)
            buf = []
            prev_len = 0
        if i % 1000 == 0:
            print(f"  解析 {i}/{len(fs)} 文件 | 暂存 {n:,} 行 | {time.time()-t0:.0f}s", flush=True)
    if buf:
        con.executemany("INSERT INTO st VALUES (?,?,?,?,?,?,?,?)", buf)
    con.commit()
    t1 = time.time()
    con.execute("CREATE INDEX ix_st ON st(code, trade_time)")
    con.commit()
    con.close()
    print(f"  暂存完成 {n:,} 行（解析 {t1-t0:.0f}s，建索引 {time.time()-t1:.0f}s）", flush=True)
    return n


def apply_stage(freq: str, since: str, until: str, dry: bool = False) -> Tuple[int, int]:
    """INSERT OR IGNORE 补缺 + UPDATE 填 amount。"""
    table = FREQ_CFG[freq][2]
    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=rw", uri=True, timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute(f"ATTACH DATABASE 'file:{STAGE_DB.as_posix()}?mode=ro' AS stg")
    where = " WHERE trade_time >= ? AND trade_time < ?"
    hi = until + " 99"          # 含 until 当天
    try:
        before = 0
        if dry:
            n_stage = con.execute("SELECT COUNT(*) FROM stg.st").fetchone()[0]
            print(f"  [dry] {table} 区间行 {before:,}；staging {n_stage:,}")
            return before, 0
        t = time.time()
        con.execute(
            f"INSERT OR IGNORE INTO {table} (code, trade_time, open, high, low, close, volume, amount, source) "
            f"SELECT code, trade_time, open, high, low, close, volume, amount, 'tdx_vipdoc' FROM stg.st "
            )
        con.commit()
        added = con.execute("SELECT changes()").fetchone()[0]
        print(f"  [1m] 新增 {added:,} 行（{time.time()-t:.0f}s）", flush=True)

        t = time.time()
        con.execute(
            f"UPDATE {table} SET amount = s.amount FROM stg.st s "
            f"WHERE {table}.code = s.code AND {table}.trade_time = s.trade_time "
            f"AND {table}.amount IS NULL")
        con.commit()
        filled = con.execute("SELECT changes()").fetchone()[0]
        print(f"  [amount] 填 {filled:,} 行（{time.time()-t:.0f}s）", flush=True)
        return before, added
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="通达信 .lc1/.lc5 分钟数据入库")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--freq", default="both", choices=["1m", "5m", "both"])
    ap.add_argument("--since", default="2026-09-15")
    ap.add_argument("--until", default="2026-11-27")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--scan-only", action="store_true")
    ap.add_argument("--limit-files", type=int, default=0)
    args = ap.parse_args(argv)

    freqs = ["1m", "5m"] if args.freq == "both" else [args.freq]
    for fq in freqs:
        fs = files_of(Path(args.root), fq)
        print(f"[{fq}] 文件 {len(fs)} 个 | 区间 {args.since} ~ {args.until}")
        if args.scan_only:
            days = set()
            for p, _m in fs[:300]:
                days.update(r[0][:10] for r in parse_lc(p))
            d = sorted(days)
            print(f"  抽样 {min(300, len(fs))} 个文件，覆盖 {len(d)} 天：{d[:2]} … {d[-2:]}")
            continue
        if not args.apply:
            build_stage(Path(args.root), fq, args.since, args.until, args.limit_files)
            apply_stage(fq, args.since, args.until, dry=True)
            continue
        build_stage(Path(args.root), fq, args.since, args.until, args.limit_files)
        apply_stage(fq, args.since, args.until)
    return 0


if __name__ == "__main__":
    sys.exit(main())

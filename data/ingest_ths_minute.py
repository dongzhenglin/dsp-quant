# -*- coding: utf-8 -*-
"""data/ingest_ths_minute.py — 把同花顺本地分钟数据导入 DSHQuant

同花顺本地分钟文件：history/<market>/{min,min5}/*.min/*.mn5
（hd1.0 容器，解析见 data/ths_reader.py）

产物（与 data/minute_reader.py 期望的布局一致）：
    data/minute/download/1m_price_zip/YYYY.zip   内含 YYYYMMDD.parquet（全市场当日 1 分钟）
    data/minute/download/5m_price_zip/YYYY.zip   内含 YYYYMMDD.parquet（全市场当日 5 分钟）
    data/minute/download/ths_csv/{1m,5m}/YYYYMMDD.csv   可选人类可读 CSV

用法：
    python data/ingest_ths_minute.py --scan
    python data/ingest_ths_minute.py --scan --freq 1m --limit 3
    python data/ingest_ths_minute.py --report          # 只看覆盖情况，不写文件
"""
from __future__ import annotations

import argparse
import io
import sys
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import ths_reader as T  # noqa: E402

THS_HIST = Path(r"C:\同花顺软件\同花顺\history")
DOWNLOAD_DIR = BASE / "data" / "minute" / "download"

MARKETS = ("shase", "sznse", "stb")
FREQ_DIR = {"1m": "min", "5m": "min5"}
FREQ_EXT = {"1m": ".min", "5m": ".mn5"}
FREQ_ZIP = {"1m": "1m_price_zip", "5m": "5m_price_zip"}


def list_files(hist: Path, freq: str, markets=MARKETS) -> list[tuple[Path, str]]:
    out = []
    ext = FREQ_EXT[freq]
    for m in markets:
        d = hist / m / FREQ_DIR[freq]
        if not d.is_dir():
            continue
        for p in sorted(d.glob(f"*{ext}")):
            if p.stat().st_size > 32:
                out.append((p, m))
    return out


def scan(hist: Path, freq: str, out_dir: Path, markets=MARKETS, limit=None,
         write_csv=False, report_only=False, chunk: int = 200) -> dict:
    """分块流式导入：每块只驻留 chunk 只标的的数据，块内按日落 shard，
    最后按日合并 shard → <year>.zip/<YYYYMMDD>.parquet。内存与文件数无关。"""
    import shutil

    files = list_files(hist, freq, markets)
    if limit:
        files = files[:limit]
    zip_dir = out_dir / FREQ_ZIP[freq]
    shard_dir = out_dir / "_tmp_ths" / freq
    if not report_only:
        zip_dir.mkdir(parents=True, exist_ok=True)
        if shard_dir.exists():
            shutil.rmtree(shard_dir)
        shard_dir.mkdir(parents=True, exist_ok=True)
    stats = {"files": 0, "bars": 0, "codes": set(), "days": set(), "errors": 0}
    days_seen: set[str] = set()

    for ci in range(0, len(files), chunk):
        block = files[ci:ci + chunk]
        per_day: dict[str, list] = defaultdict(list)
        for p, m in block:
            try:
                for bar in T.iter_bars(p, m):
                    per_day[bar["trade_time"][:10]].append(bar)
                    stats["bars"] += 1
                stats["files"] += 1
                stats["codes"].add(T.normalize_code(p.stem, m))
            except Exception as e:  # noqa: BLE001
                stats["errors"] += 1
                print(f"  [跳过] {p.name}: {str(e)[:70]}")
        if report_only:
            days_seen |= set(per_day)
            continue
        for day, bars in per_day.items():
            days_seen.add(day)
            df = pd.DataFrame(bars)
            df["source"] = "ths"
            df = df[["code", "trade_time", "open", "high", "low", "close",
                     "volume", "amount", "source"]]
            df.to_parquet(shard_dir / f"{day}.{ci:05d}.parquet", index=False)
        per_day.clear()

    if not report_only:
        for day in sorted(days_seen):
            shards = sorted(shard_dir.glob(f"{day}.*.parquet"))
            if not shards:
                continue
            df = pd.concat([pd.read_parquet(s) for s in shards], ignore_index=True)
            df = df.sort_values(["code", "trade_time"]).reset_index(drop=True)
            stamp = day.replace("-", "")
            src = shard_dir / f"{stamp}.parquet"
            df.to_parquet(src, index=False)
            zp = zip_dir / f"{stamp[:4]}.zip"
            with zipfile.ZipFile(zp, "a", zipfile.ZIP_DEFLATED) as zf:
                name = f"{stamp}.parquet"
                if name in zf.namelist():
                    zf.remove(name)
                zf.write(src, name)
            if write_csv:
                csv_dir = out_dir / "ths_csv" / freq
                csv_dir.mkdir(parents=True, exist_ok=True)
                df.to_csv(csv_dir / f"{stamp}.csv", index=False, encoding="utf-8-sig")
            src.unlink(missing_ok=True)
            for s in shards:
                s.unlink(missing_ok=True)
        shutil.rmtree(shard_dir, ignore_errors=True)

    stats["codes"] = len(stats["codes"])
    stats["days"] = sorted(days_seen)
    return stats


def report(hist: Path, markets=MARKETS) -> None:
    for freq in ("1m", "5m"):
        files = list_files(hist, freq, markets)
        if not files:
            print(f"[{freq}] 无文件")
            continue
        days = set()
        codes = 0
        for p, m in files:
            try:
                meta, rows = T.parse_hd1(p)
                codes += 1
                if meta.freq != "1d":
                    days |= {r[0] >> 11 for r in rows}
            except Exception:
                pass
        mapped = sorted(T.DAY_INDEX.get(d, f"#{d}") for d in days)
        # ★全部文件解析失败（坏文件被上面 except 吞掉）时 mapped 为空 → 原 mapped[0] 直接 IndexError
        rng = f"{mapped[0]} .. {mapped[-1]}" if mapped else "—（无可用日序号映射）"
        print(f"[{freq}] {len(files)} 个文件 / {codes} 只 | "
              f"覆盖 {len(days)} 个交易日: {rng}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="扫描同花顺目录并写出分日 parquet")
    ap.add_argument("--report", action="store_true", help="只报告覆盖情况")
    ap.add_argument("--hist", default=str(THS_HIST), help="同花顺 history 目录")
    ap.add_argument("--out", default=str(DOWNLOAD_DIR), help="输出目录")
    ap.add_argument("--freq", choices=["1m", "5m", "all"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--csv", action="store_true", help="同时导出 CSV")
    args = ap.parse_args()

    hist = Path(args.hist)
    assert hist.is_dir(), f"找不到同花顺 history 目录: {hist}"
    if args.report:
        report(hist)
        sys.exit(0)
    if not args.scan:
        ap.print_help()
        sys.exit(0)
    freqs = ["1m", "5m"] if args.freq == "all" else [args.freq]
    for freq in freqs:
        print(f"=== 导入 {freq} ===")
        st = scan(hist, freq, Path(args.out), limit=args.limit, write_csv=args.csv)
        ds = st["days"]
        print(f"  文件 {st['files']} / 标的 {st['codes']} / 记录 {st['bars']:,} / "
              f"交易日 {len(ds)}" + (f" ({ds[0]}..{ds[-1]})" if ds else "") +
              (f" / 失败 {st['errors']}" if st["errors"] else ""))

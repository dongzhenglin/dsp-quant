# -*- coding: utf-8 -*-
"""data/finish_minute_mootdx.py — mootdx 分钟数据的收尾两步

1) 回灌 minute.db：把已落盘的 1m/5m parquet 写进 data/cache/minute.db
   （minute_1m / minute_5m，与 data/ingest_minute.py 同构）
2) 完成度报告：逐交易日标的数 / 缺口清单 / 行数异常，输出 md + csv

用法：
    python data/finish_minute_mootdx.py --codes-file data/hs300_codes.txt \
        --start 2024-01-01 --end 2026-09-11 --freq all
    python data/finish_minute_mootdx.py --report-only ...
    python data/finish_minute_mootdx.py --backfill-only --mode replace ...
"""
from __future__ import annotations

import argparse
import io
import sqlite3
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
DOWNLOAD = BASE / "data" / "minute" / "download"
MINUTE_DB = BASE / "data" / "cache" / "minute.db"
BARS_DB = BASE / "data" / "cache" / "bars.db"
FREQ_ZIP = {"1m": "1m_price_zip", "5m": "5m_price_zip"}
BARS_PER_DAY = {"1m": 240, "5m": 48}


def zip_day_df(out_dir: Path, freq: str, day: str) -> pd.DataFrame:
    zp = out_dir / FREQ_ZIP[freq] / f"{day[:4]}.zip"
    if not zp.exists():
        return pd.DataFrame()
    name = f"{day}.parquet"
    try:
        with zipfile.ZipFile(zp) as zf:
            if name not in zf.namelist():
                return pd.DataFrame()
            return pd.read_parquet(io.BytesIO(zf.read(name)))
    except Exception:  # noqa: BLE001
        return pd.DataFrame()


def daterange(a: str, b: str):
    d0 = datetime.strptime(a, "%Y-%m-%d").date()
    d1 = datetime.strptime(b, "%Y-%m-%d").date()
    d = d0
    while d <= d1:
        yield d.strftime("%Y%m%d")
        d = d.fromordinal(d.toordinal() + 1)


def trading_calendar(start: str, end: str, freq: str, out_dir: Path) -> list:
    """优先用 bars.db 的交易日历；取不到就退回 zip 里出现过的日期。"""
    days = []
    if BARS_DB.exists():
        try:
            con = sqlite3.connect(f"file:{BARS_DB}?mode=ro", uri=True)
            days = [r[0].replace("-", "") for r in con.execute(
                "select distinct date from daily_bar where date>=? and date<=? order by date",
                (start, end))]
            con.close()
        except Exception:  # noqa: BLE001
            days = []
    if not days:
        all_days = set()
        for freq_k in (freq,) if freq != "all" else ("1m", "5m"):
            zdir = out_dir / FREQ_ZIP[freq_k]
            for zp in zdir.glob("*.zip"):
                with zipfile.ZipFile(zp) as zf:
                    all_days |= {Path(n).stem for n in zf.namelist() if n.endswith(".parquet")}
        days = sorted(d for d in all_days if start.replace("-", "") <= d <= end.replace("-", ""))
    return days


def load_codes(path: str | None):
    if not path:
        return None
    txt = Path(path).read_text(encoding="utf-8")
    toks = [t.strip() for t in txt.replace(",", "\n").split() if t.strip()]
    out = set()
    for t in toks:
        if "." in t:
            out.add(t)
        else:
            t = t.zfill(6)
            mkt = "SH" if t.startswith(("6", "9", "5")) else ("BJ" if t.startswith("92") else "SZ")
            out.add(f"{t}.{mkt}")
    return out


# --------------------------------------------------------------------------- #
def backfill(freq: str, days: list, codes: set | None, out_dir: Path,
             mode: str = "ignore") -> dict:
    table = "minute_1m" if freq == "1m" else "minute_5m"
    MINUTE_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(MINUTE_DB)
    con.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
        code TEXT, trade_time TEXT, open REAL, high REAL, low REAL, close REAL,
        volume REAL, amount REAL, source TEXT, PRIMARY KEY (code, trade_time))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_%s_code ON %s(code)" % (table, table))
    st = {"days": 0, "inserted": 0, "skipped": 0}
    verb = "REPLACE" if mode == "replace" else "IGNORE"
    for day in days:
        df = zip_day_df(out_dir, freq, day)
        if df.empty:
            continue
        df = df[df["source"].astype(str).str.startswith("mootdx")]
        if codes:
            df = df[df["code"].isin(codes)]
        if df.empty:
            continue
        rows = [(r.code, r.trade_time, r.open, r.high, r.low, r.close,
                 r.volume, r.amount, r.source) for r in df.itertuples(index=False)]
        before = con.total_changes
        con.executemany(
            f"INSERT OR {verb} INTO {table} "
            "(code, trade_time, open, high, low, close, volume, amount, source) "
            "VALUES (?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
        changed = con.total_changes - before
        st["days"] += 1
        st["inserted"] += changed
        st["skipped"] += len(rows) - changed
    con.close()
    return st


def report(freq: str, days: list, codes: set | None, out_dir: Path,
           report_dir: Path) -> dict:
    per_day: dict[str, dict] = {}
    code_days: dict[str, int] = defaultdict(int)
    bad_rows: list[tuple] = []
    expect_rows = BARS_PER_DAY[freq]
    for day in days:
        df = zip_day_df(out_dir, freq, day)
        if df.empty:
            per_day[day] = {"codes": 0, "rows": 0, "missing": sorted(codes) if codes else []}
            continue
        df = df[df["source"].astype(str).str.startswith("mootdx")]
        if codes:
            df = df[df["code"].isin(codes)]
        cnt = df.groupby("code").size()
        present = set(cnt.index)
        for c, n in cnt.items():
            code_days[c] += 1
            if n != expect_rows:
                bad_rows.append((c, day, int(n)))
        per_day[day] = {
            "codes": len(present), "rows": int(len(df)),
            "missing": sorted(codes - present) if codes else [],
        }

    universe = sorted(codes) if codes else sorted(code_days)
    n_days = len(days)
    all_missing_days = [(d, len(v["missing"])) for d, v in per_day.items() if v["missing"]]
    thin_codes = [(c, code_days.get(c, 0)) for c in universe if code_days.get(c, 0) < n_days]
    full_days = sum(1 for v in per_day.values() if not v["missing"])

    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{days[0]}_{days[-1]}" if days else "empty"
    csv_p = report_dir / f"分钟完成度_{freq}_{stamp}.csv"
    md_p = report_dir / f"分钟完成度_{freq}_{stamp}.md"
    with csv_p.open("w", encoding="utf-8-sig", newline="") as f:
        f.write("date,codes_present,rows,missing_count,missing_codes\n")
        for d in days:
            v = per_day[d]
            f.write(f"{d},{v['codes']},{v['rows']},{len(v['missing'])},"
                    f"{'|'.join(v['missing'])}\n")

    with md_p.open("w", encoding="utf-8") as f:
        f.write(f"# 分钟数据完成度报告（{freq}）\n\n")
        f.write(f"- 区间：**{days[0]} ~ {days[-1]}**（交易日 {n_days} 个）\n")
        f.write(f"- 标的池：{len(universe)} 只\n")
        f.write(f"- **满覆盖交易日：{full_days}/{n_days}**"
                f"（{'每日 ' + str(len(universe)) + ' 只全到' if full_days == n_days else '未全到' }）\n")
        f.write(f"- 每交易日应有 {expect_rows} 根（{freq}）\n\n")
        f.write("## 1. 每日标的数（缺口日）\n\n")
        if all_missing_days:
            f.write("| 日期 | 到齐 | 缺 | 缺失代码 |\n|---|---|---|---|\n")
            for d in days:
                v = per_day[d]
                if v["missing"]:
                    f.write(f"| {d} | {v['codes']} | {len(v['missing'])} | "
                            f"{' '.join(v['missing'][:12])}"
                            f"{' …' if len(v['missing']) > 12 else ''} |\n")
        else:
            f.write("无缺口，每日全部到齐。\n")
        f.write("\n## 2. 标的覆盖天数不足\n\n")
        if thin_codes:
            f.write(f"共 {len(thin_codes)} 只未覆盖全部 {n_days} 个交易日：\n\n")
            f.write("| 代码 | 覆盖天数 | 缺失天数 |\n|---|---|---|\n")
            for c, n in sorted(thin_codes, key=lambda x: x[1]):
                f.write(f"| {c} | {n} | {n_days - n} |\n")
        else:
            f.write(f"全部 {len(universe)} 只均覆盖 {n_days} 个交易日。\n")
        f.write("\n## 3. 行数异常（不足整日根数）\n\n")
        if bad_rows:
            f.write(f"共 {len(bad_rows)} 处（应为 {expect_rows} 根/日）：\n\n")
            f.write("| 代码 | 日期 | 实际根数 |\n|---|---|---|\n")
            for c, d, n in bad_rows[:300]:
                f.write(f"| {c} | {d} | {n} |\n")
            if len(bad_rows) > 300:
                f.write(f"\n（仅列前 300 条，其余见 CSV）\n")
        else:
            f.write(f"无异常：每个 (代码, 交易日) 均为 {expect_rows} 根。\n")

    return {"md": str(md_p), "csv": str(csv_p), "days": n_days, "codes": len(universe),
            "full_days": full_days, "thin_codes": len(thin_codes), "bad_rows": len(bad_rows)}


def main() -> None:
    ap = argparse.ArgumentParser(description="mootdx 分钟数据：回灌 minute.db + 完成度报告")
    ap.add_argument("--codes-file", default=str(BASE / "data" / "hs300_codes.txt"))
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--freq", choices=["1m", "5m", "all"], default="all")
    ap.add_argument("--out", default=str(DOWNLOAD))
    ap.add_argument("--report-dir", default=str(BASE / "report"))
    ap.add_argument("--mode", choices=["ignore", "replace"], default="ignore",
                    help="写库冲突策略，默认 ignore（不覆盖已有 akshare/tencent 数据）")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--backfill-only", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out)
    codes = load_codes(args.codes_file)
    freqs = ["1m", "5m"] if args.freq == "all" else [args.freq]
    for freq in freqs:
        print(f"=== {freq} ===")
        days = trading_calendar(args.start, args.end, freq, out_dir)
        days = [d for d in days if zip_day_df(out_dir, freq, d) is not None or True]
        # 只保留真的有 parquet 的交易日（外加报告里显式标注缺口）
        have = [d for d in days if not zip_day_df(out_dir, freq, d).empty]
        print(f"  交易日 {len(days)} 个，其中有 parquet 的 {len(have)} 个")
        if not args.report_only:
            st = backfill(freq, have, codes, out_dir, mode=args.mode)
            print(f"  → 回灌 minute.db：{st['days']} 天，写入 {st['inserted']:,} 行，"
                  f"跳过冲突 {st['skipped']:,} 行（mode={args.mode}）")
        if not args.backfill_only:
            rp = report(freq, days, codes, out_dir, Path(args.report_dir))
            print(f"  → 报告：{rp['md']}")
            print(f"     满覆盖 {rp['full_days']}/{rp['days']} 天；"
                  f"覆盖不足的标的 {rp['thin_codes']} 只；行数异常 {rp['bad_rows']} 处")


if __name__ == "__main__":
    main()

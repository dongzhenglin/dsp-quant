# -*- coding: utf-8 -*-
r"""data/ingest_tdx_lc1.py — 用**通达信盘后 1 分钟数据**（`vipdoc/*/minline/*.lc1`）补 1m 缺口。

## 为什么用它（2026-10-04 实测）
本仓 1m 的**最后一个真缺口**是 `2026-09-16 / 09-21 / 09-22` 的**沪深个股**（同花顺只有北交所/三板
~945~1,042 只/日；供应商 zip 止于 09-14）。用户在通达信里做了「盘后数据下载」后，
`C:\new_tdx\vipdoc\{{sh,sz,bj}}\minline\*.lc1` 出现 **9,417 个文件 / 1,126 万条分钟**，
覆盖 **2026-09-16~09-22 共 5 个交易日、每日 9,378~9,398 只**。

## `.lc1` 格式（32 字节/条，★2026-10-04 实测破译并逐位对拍）
```
u16 date      = (year - 2004) * 2048 + month * 100 + day
u16 time      = hour * 60 + minute
f32 open, high, low, close      单位 元
f32 amount                      单位 元
i32 volume                      单位 股
i32 reserved
```
**对拍证据**（`_audit3\probe_lc1.py`）：`sh600519.lc1` 逐日聚合 vs
`bars.db::daily_bar(adjust='none')`，**O/H/L/C/volume 全等**
（2026-09-16：1273.93/1274.98/1254.10/1258.00、2,623,500 == 2623500.0），5/5 日吻合。

★**天然合本仓口径**：每日 **240 根、09:31~15:00**，**不含 09:30 集合竞价根**
（与 `build_minute_factors` 的 240 根约定一致，无需丢弃任何根）。
★与同花顺的差别：**`.lc1` 带 amount（元）**，同花顺没有 ⇒ 本工具落地时 `amount` 有值。

## 覆盖边界（诚实声明）
通达信「盘后数据下载」的 1 分钟数据**只给最近 5 个交易日**（实测 09-16~09-22）。
更早的 1m（如 2026-08-03~09-11）**不能**靠它补——那一段本来就在供应商年度 zip 里
（1m zip 的 08 月段 1,848~2,039 只/日、09-14 达 5,218 只/日全市场），`load_day()` 一直从 zip 取。

## 用法
```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"
& $py -X utf8 data\ingest_tdx_lc1.py --scan            # 体检：覆盖/对拍（不写盘）
& $py -X utf8 data\ingest_tdx_lc1.py --apply           # 落地（并集合并，只补不缩）
& $py -X utf8 data\ingest_tdx_lc1.py --apply --all     # 连非 bars.db 标的（基金/债券）一起落
```
**安全**：按 `(code, trade_time)` 取**并集**（同 code 已有且根数 ≥ 本次则跳过）；
写盘用临时文件 + 原子替换；每日对拍 HLCV 不达标（<95%）则**拒写该日**。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import struct
import sys
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pyarrow as pa                                            # noqa: E402
import pyarrow.parquet as pq                                    # noqa: E402

VIPOdoc = Path(os.environ.get("TDX_VIPDOC") or r"C:\new_tdx\vipdoc")
OUT_1M = BASE / "data" / "minute" / "backfill" / "1m"
BARS_DB = BASE / "data" / "cache" / "bars.db"
STRUCT32 = struct.Struct("<HH5fii")
SOURCE_TAG = "tdx_lc1"
# ★2026-10-05：同一工具兼管 5 分钟（通达信 `fzline/*.lc5`，**record 布局与 .lc1 完全相同**）。
#   实测 600519 的 .lc5 = 48 根/日（09:35~15:00），与本仓 5m 口径一致。
FREQ_CFG = {
    "1m": {"sub": "minline", "glob": "*.lc1", "out": BASE / "data" / "minute" / "backfill" / "1m",
           "tag": "tdx_lc1"},
    "5m": {"sub": "fzline", "glob": "*.lc5", "out": BASE / "data" / "minute" / "backfill" / "5m",
           "tag": "tdx_lc5"},
}


def log(msg: str) -> None:
    print(msg, flush=True)


def parse_lc1(path: Path):
    """→ [(day8, 'HH:MM', o,h,l,c, volume, amount)]"""
    b = path.read_bytes()
    n = len(b) // 32
    out = []
    for k in range(n):
        date, tm, o, h, l, c, amt, vol, _res = STRUCT32.unpack_from(b, k * 32)
        if o <= 0 or c <= 0:
            continue
        y = date // 2048 + 2004
        m = (date % 2048) // 100
        d = (date % 2048) % 100
        if not (1 <= m <= 12 and 1 <= d <= 31):
            continue
        out.append((f"{y:04d}{m:02d}{d:02d}", "%02d:%02d" % (tm // 60, tm % 60),
                    float(o), float(h), float(l), float(c), float(vol), float(amt)))
    return out


def tdx_code(stem: str) -> str | None:
    """sh600519 → 600519.SH / sz000001 → 000001.SZ / bj920971 → 920971.BJ"""
    s = stem.lower()
    for pfx, suffix in (("sh", "SH"), ("sz", "SZ"), ("bj", "BJ"), ("ds", "DS")):
        if s.startswith(pfx):
            code = s[len(pfx):]
            if len(code) == 6 and code.isdigit():
                return f"{code}.{suffix}"
    return None


def barsdb_codes() -> set:
    if not BARS_DB.exists():
        return set()
    con = sqlite3.connect(f"file:{BARS_DB}?mode=ro", uri=True)
    s = {str(r[0]).upper() for r in con.execute("SELECT DISTINCT code FROM daily_bar")}
    con.close()
    return s


def verify_day(day8: str, per_code: dict) -> dict:
    """TDX 分钟聚合日线 vs bars.db（HLCV 闸门；open 单列报告）。"""
    st = {"n": 0, "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0, "all_hlcv": 0, "bad": []}
    if not BARS_DB.exists():
        return st
    iso = f"{day8[:4]}-{day8[4:6]}-{day8[6:]}"
    con = sqlite3.connect(f"file:{BARS_DB}?mode=ro", uri=True)
    for code, bars in per_code.items():
        r = con.execute("SELECT open,high,low,close,volume FROM daily_bar "
                        "WHERE code=? AND date=? AND adjust='none'", (code, iso)).fetchone()
        if not r:
            continue
        o = bars[0][2]; h = max(b[3] for b in bars); l = min(b[4] for b in bars); c = bars[-1][5]
        v = sum(b[6] for b in bars)
        st["n"] += 1
        d = {"open": abs(o - r[0]) <= 0.011, "high": abs(h - r[1]) <= 0.011,
             "low": abs(l - r[2]) <= 0.011, "close": abs(c - r[3]) <= 0.011,
             "volume": abs(v - r[4]) <= max(1.0, r[4] * 0.005)}
        for k, ok in d.items():
            st[k] += int(ok)
        if d["high"] and d["low"] and d["close"] and d["volume"]:
            st["all_hlcv"] += 1
        elif len(st["bad"]) < 5:
            st["bad"].append((code, (round(o, 2), round(h, 2), round(l, 2), round(c, 2), round(v)),
                              r, d))
    con.close()
    return st


def detect_code_style(codes) -> str:
    """一组代码里 'suffix'(000001.SZ) 还是 'bare'(000001) 占多数。"""
    codes = set(codes)
    if not codes:
        return "suffix"
    s = sum(1 for c in codes if "." in c)
    return "suffix" if s * 2 > len(codes) else "bare"


def dir_code_style(out_dir: Path) -> str:
    seen = set()
    for p in sorted(out_dir.glob("*.parquet"))[-8:]:
        try:
            seen |= set(pq.read_table(p, columns=["code"]).column("code").to_pylist()[:200])
        except Exception:
            continue
    return detect_code_style(seen)


def write_day(freq: str, day8: str, rows: list, dir_style: str) -> tuple[int, int]:
    """rows = [(code, 'YYYY-MM-DD HH:MM:SS', o,h,l,c, vol, amt)]；并集合并。

    ★代码写法必须**按目标文件自身**判定（不能只看目录）：目录里 `bare` 与 `suffix` 两种并存
      （实测 5m 目录既有 `000012.SZ` 也有裸 `000001`）。若用目录多数派去格式化新行，
      同一只票会以两种写法同时存在 ⇒ 并集去重（按 code 字符串）失效、产生重复标的。
    """
    import pandas as pd
    cfg = FREQ_CFG[freq]
    out_dir = cfg["out"]
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{day8}.parquet"
    cols = ["code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source"]

    old = None
    if p.exists():
        old = pq.read_table(p).to_pandas()
    # 目标文件优先；文件不存在才退回目录级写法
    style = detect_code_style(set(old["code"])) if old is not None and len(old) else dir_style

    new = pd.DataFrame(rows, columns=["code", "trade_time", "open", "high", "low",
                                      "close", "volume", "amount"])
    if style == "bare":
        new["code"] = new["code"].str.split(".").str[0]
    new["source"] = cfg["tag"]
    new = new[cols]

    if old is not None and len(old):
        old_cnt = old.groupby("code").size()
        new_cnt = new.groupby("code").size()
        keep = [c for c in new_cnt.index if c not in old_cnt.index or new_cnt[c] > old_cnt[c]]
        add = new[new["code"].isin(keep)]
        merged = pd.concat([old[~old["code"].isin(keep)], add], ignore_index=True)
        n_add = len(keep)
    else:
        merged = new
        n_add = merged["code"].nunique()
    merged = merged.sort_values(["code", "trade_time"]).reset_index(drop=True)
    # ★2026-10-05 入口守门：写出前一律过 schema registry（列集合/类型/列序/代码写法）。
    #   这样"后续每日新下载数据"与存量保持同一 schema，不会再产生 9 列/11 列并存的漂移。
    try:
        sys.path.insert(0, str(BASE))
        from data.schema_registry import load_schema, standardize, validate
        _spec = load_schema()
        _sch = _spec['schemas']['minute_bar_day']
        merged = standardize(merged, _sch, _spec)
        _bad = validate(merged, _sch, _spec)
        if _bad:
            log(f'      [守门警告] {day8} {freq}: {_bad[:3]}')
    except Exception as _e:                                          # noqa: BLE001
        log(f'      [守门跳过] {type(_e).__name__}: {str(_e)[:60]}')
    tmp = out_dir / f".{day8}.tmp.parquet"
    pq.write_table(pa.Table.from_pandas(merged, preserve_index=False), tmp)
    os.replace(tmp, p)
    return n_add, merged["code"].nunique()


def main() -> int:
    ap = argparse.ArgumentParser(description="用通达信盘后数据补 backfill 分钟缺口（.lc1=1m / .lc5=5m）")
    ap.add_argument("--apply", action="store_true", help="写盘（默认只体检）")
    ap.add_argument("--scan", action="store_true", help="只体检（默认行为）")
    ap.add_argument("--freq", default="1m,5m", help="频率：1m / 5m / 1m,5m（默认都处理）")
    ap.add_argument("--all", action="store_true", help="连 bars.db 里没有的标的（基金/债券）一起落")
    ap.add_argument("--vipdoc", default="", help="覆盖通达信 vipdoc 根目录")
    ap.add_argument("--min-match", type=float, default=0.95, help="对拍达标率下限")
    args = ap.parse_args()

    global VIPOdoc
    if args.vipdoc:
        VIPOdoc = Path(args.vipdoc)
    if not VIPOdoc.is_dir():
        log(f"[错误] 通达信 vipdoc 不存在: {VIPOdoc}")
        return 2
    log(f"TDX vipdoc = {VIPOdoc}")

    freqs = [f for f in args.freq.split(",") if f in FREQ_CFG]
    if not freqs:
        log(f"[错误] --freq 需含 1m / 5m，收到 {args.freq!r}")
        return 2

    known = None if args.all else barsdb_codes()
    if known is not None:
        log(f"bars.db 标的白名单 {len(known):,} 个（--all 可关闭该过滤）")

    grand = 0
    for freq in freqs:
        cfg = FREQ_CFG[freq]
        per_day: dict[str, dict] = defaultdict(dict)
        skipped = defaultdict(int)
        files = 0
        for mkt in ("sh", "sz", "bj", "ds"):
            d = VIPOdoc / mkt / cfg["sub"]
            if not d.is_dir():
                continue
            for f in sorted(d.glob(cfg["glob"])):
                files += 1
                code = tdx_code(f.stem)
                if code is None:
                    skipped["代码无法解析"] += 1
                    continue
                if known is not None and code not in known:
                    skipped["不在 bars.db"] += 1
                    continue
                try:
                    rows = parse_lc1(f)
                except Exception as e:                                      # noqa: BLE001
                    skipped[f"读取失败:{type(e).__name__}"] += 1
                    continue
                if not rows:
                    skipped["空文件"] += 1
                    continue
                by = defaultdict(list)
                for r in rows:
                    by[r[0]].append(r)
                for day8, rs in by.items():
                    per_day[day8][code] = rs
        log(f"\n[{freq}] 扫描 {files:,} 个 {cfg['glob']}；"
            f"命中 {sum(len(v) for v in per_day.values()):,} 只次")
        if skipped:
            log("  跳过统计: " + ", ".join(f"{k}={v:,}" for k, v in skipped.items()))
        if not per_day:
            log(f"  [{freq}] 无数据（{cfg['sub']} 为空？）")
            continue

        days = sorted(per_day)
        log(f"  覆盖交易日 {len(days)} 天: {days[0]} .. {days[-1]}")
        style = dir_code_style(cfg["out"])
        log(f"  目标目录 {cfg['out'].name} 代码写法 = {style}")

        for day8 in days:
            per_code = per_day[day8]
            rows = [(c, f"{day8[:4]}-{day8[4:6]}-{day8[6:]} {r[1]}:00",
                     r[2], r[3], r[4], r[5], r[6], r[7]) for c, rs in per_code.items() for r in rs]
            st = verify_day(day8, per_code)
            n = st["n"]
            if n:
                rate = st["all_hlcv"] / n
                log(f"  {day8}: TDX {len(per_code):,} 只 / {len(rows):,} 行 | 对拍(HLCV) "
                    f"{st['all_hlcv']}/{n} = {rate:.1%} | 逐字段 open {st['open']}/{n}, "
                    f"high {st['high']}/{n}, low {st['low']}/{n}, close {st['close']}/{n}, "
                    f"volume {st['volume']}/{n}")
            else:
                rate = float("nan")
                log(f"  {day8}: TDX {len(per_code):,} 只 / {len(rows):,} 行 | bars.db 无可比样本")
            for b in st["bad"][:3]:
                log(f"      反例 {b[0]}: TDX={b[1]} bars={b[2]} 逐项={b[3]}")
            if not args.apply:
                continue
            if n and rate < args.min_match:
                log(f"      [拒写] 对拍达标率 {rate:.1%} < {args.min_match:.0%}")
                continue
            n_add, n_tot = write_day(freq, day8, rows, style)
            grand += n_add
            log(f"      → 写入 backfill/{freq}/{day8}.parquet：新增 {n_add:,} 只，文件共 {n_tot:,} 只")

    if not args.apply:
        log("\n[体检] 未写盘。加 --apply 落地。")
    else:
        log(f"\n[完成] 累计新增 {grand:,} 只次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tools/fill_minute_amount.py — 用「数据源软件」的 eltdx 通道补分钟线成交额。

## 为什么选 eltdx（2026-11-27 选源结论）

本机现有分钟数据源是否提供 **amount（成交额）**，逐一实测/读码：

| 源 | 提供 amount | 证据 |
|---|---|---|
| `eltdx_tdx:minute_bar` | ✅ **元** | 直连 7709 协议 `bars.get`，`b.amount` 字段；实测 60 根 0 空值 |
| `datatool:minute_bar` | ⚠️ 代码解析了 amount，但本机 `vipdoc/minline` **为空** | sources.yaml 注释 2026-10-02 实测 |
| `akshare`(东财)/`efinance` | ⚠️ 有成交额列，但 push2 被限流（实测 5m 返回 0 行） | `stock_zh_a_hist_min_em` 实测 |
| `sina` / `tencent` / `mootdx_fenshi` / `ths` | ❌ 不提供 | 各模块注释 + 12.6 亿行 NULL 的 `source` 分布 |
| `minute_native`(腾讯) | ❌ 写死 `amount=None` | `minute_native.py:295` |

⇒ **唯一现在就能拿到真实成交额的通道是 eltdx**（TDX 协议，`volume_lots` 手 ×100 = 股，`amount` 已是元）。

## 能力边界（必须知道）

- eltdx 的分钟 K 是**最近 N 根**（`eltdx_minute_count`，上限 800 ≈ 3.3 个交易日 @1m），
  **不能回补 2020–2026 的历史**；历史 1 分钟成交额在本机现有工具里**没有可用源**。
- 本库 `minute.db` 的 1m 数据**停在 2026-09-14**（126,945,971 行，全部 amount=NULL）
  ⇒ 用 eltdx 补"已有行"会是 **0 匹配**；要产生数据必须 `--insert-missing` 写入新行。

## 用法

    # 只把已存在行的 amount 补上（不新增行）
    <py> -B -X utf8 tools/fill_minute_amount.py --fill-existing

    # 下载最近 1 个交易日并**写入缺失行**（带 amount），先小批试跑
    <py> -B -X utf8 tools/fill_minute_amount.py --insert-missing --days 1 --limit-codes 50 --apply

    # 全市场最近 2 日
    <py> -B -X utf8 tools/fill_minute_amount.py --insert-missing --days 2 --apply
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
DS_ROOT = Path("D:/DEEPSEEK/数据源软件")
MINUTE_DB = ROOT / "data" / "cache" / "minute.db"
BARS_DB = ROOT / "data" / "cache" / "bars.db"

sys.path.insert(0, str(DS_ROOT))
sys.path.insert(0, str(ROOT))


def norm_code(code: str) -> str:
    """统一成仓库口径 `600519.SH`（minute.db 既有 1.27 亿行全部带后缀）。"""
    try:
        from data.code_norm import to_suffix
        return to_suffix(str(code))
    except Exception:                                             # noqa: BLE001
        c = str(code).strip().upper()
        if "." in c:
            return c
        if c[:1] in ("6", "9"):
            return c + ".SH"
        if c[:1] in ("4", "8"):
            return c + ".BJ"
        return c + ".SZ"


def agg_5m(days: List[str], apply: bool, force: bool = False) -> Tuple[int, int]:
    """把 minute_1m 的这些交易日聚合成 5 分钟线，写入 minute_5m（source='eltdx_agg5m'）。

    ★口径：A 股 5 分钟线的标签是**区间末尾**（09:31–09:35 → 09:35），
      所以分组键用 `ceil('5min')`（09:35 仍是 09:35，09:31 → 09:35，11:30 → 11:30）。
      open=首、high=max、low=min、close=末、volume/amount=求和（全空留空）。

    ★性能/幂等：默认**跳过该日 5m 已有数据的日期**（约 5,574 行/日 × 48 根），
      只有新日或 `--force-agg` 才重算 —— 否则每天都要重写 27 万行（实测 360s），
      而正常增量只需 60~90s。
    """
    import pandas as pd

    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=rw" if apply
                          else f"file:{MINUTE_DB.as_posix()}?mode=ro", uri=True, timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    try:
        todo = list(days)
        if not force:
            done = covered_days_5m()
            todo = [d for d in days if d not in done]
            if not todo:
                return 0, 0
        ph = ",".join("?" * len(todo))
        df = pd.read_sql_query(
            f"SELECT code, trade_time, open, high, low, close, volume, amount "
            f"FROM minute_1m WHERE substr(trade_time,1,10) IN ({ph})", con, params=todo)
        if df.empty:
            return 0, 0
        df["ts"] = pd.to_datetime(df["trade_time"])
        df["bucket"] = df["ts"].dt.ceil("5min")
        g = df.groupby(["code", "bucket"], sort=True)
        out = pd.DataFrame({
            "code": g.size().index.get_level_values(0),
            "trade_time": g.size().index.get_level_values(1).strftime("%Y-%m-%d %H:%M:%S"),
            "open": g["open"].first().to_numpy(),
            "high": g["high"].max().to_numpy(),
            "low": g["low"].min().to_numpy(),
            "close": g["close"].last().to_numpy(),
            "volume": g["volume"].sum(min_count=1).to_numpy(),
            "amount": g["amount"].sum(min_count=1).to_numpy(),
        })
        out["source"] = "eltdx_agg5m"
        if not apply:
            return len(df), len(out)
        con.executemany(
            "INSERT OR REPLACE INTO minute_5m "
            "(code, trade_time, open, high, low, close, volume, amount, source) VALUES (?,?,?,?,?,?,?,?,?)",
            out[["code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source"]]
            .itertuples(index=False, name=None))
        con.commit()
        return len(df), len(out)
    finally:
        con.close()


def upsert_bar_meta(meta: Dict[str, List], apply: bool) -> int:
    """维护 minute.db::bar_meta（本工具绕过 ingest_minute 直接写库，元数据自己补）。

    ★只写**本次实际插入**的代码（不再对 minute_1m 做 GROUP BY code —— 那要全表扫 1.29 亿行，
      实测 320s；改成边写边记，O(插入行数)）。
    """
    if not apply or not meta:
        return 0
    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=rw", uri=True, timeout=120)
    try:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        con.executemany(
            "INSERT OR REPLACE INTO bar_meta (source, code, start_time, end_time, rows, updated_at) "
            "VALUES ('eltdx_1m', ?, ?, ?, ?, ?)",
            [(c, v[0], v[1], v[2], now) for c, v in meta.items()])
        con.commit()
        return len(meta)
    finally:
        con.close()


def trading_days(n: int) -> List[str]:
    con = sqlite3.connect(f"file:{BARS_DB.as_posix()}?mode=ro", uri=True)
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' AND date<=date('now','+8 hours') "
        "ORDER BY date DESC LIMIT ?", (n,))]
    con.close()
    return sorted(days)


def all_codes(limit: int = 0) -> List[str]:
    """全 A 代码。★优先读 `data/all_codes.txt`（5,904 行、毫秒级）；
    退路才是 `SELECT DISTINCT code FROM daily_bar`（实测 150s+，别在日链里跑）。"""
    p = ROOT / "data" / "all_codes.txt"
    if p.is_file():
        codes = [norm_code(line.strip()) for line in p.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    else:
        con = sqlite3.connect(f"file:{BARS_DB.as_posix()}?mode=ro", uri=True)
        rows = con.execute("SELECT DISTINCT code FROM daily_bar WHERE adjust='qfq'").fetchall()
        con.close()
        codes = [r[0] for r in rows]
    return codes[:limit] if limit else codes


def covered_days_5m() -> set:
    """minute_5m 已覆盖的交易日集合（一次 5.4s，避免逐日 substr 全表扫）。"""
    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=ro", uri=True)
    try:
        return {r[0] for r in con.execute("SELECT DISTINCT substr(trade_time,1,10) FROM minute_5m")}
    finally:
        con.close()


def fetch_bars(codes: List[str], count: int, period: str = "1m") -> List[Dict[str, Any]]:
    """调 eltdx 适配器取分钟 K（amount 为元，volume_lots 为手）。"""
    from datasource.adapters import eltdx_tdx  # 延迟导入：只有本工具需要

    task = {"codes": codes}
    ctx = {"settings": {"eltdx_minute_period": period, "eltdx_minute_count": count,
                        "eltdx_minute_max_codes": len(codes)}}
    res = eltdx_tdx.minute_bar(task, ctx)
    if not res.ok or not res.targets:
        raise RuntimeError(f"eltdx 取数失败: {res.message}")
    path = Path(res.targets[0])
    import pandas as pd
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_json(path)
    return df.to_dict("records")



def ingest_backfill(freq: str = "1m", apply: bool = True, force: bool = False,
                    limit_days: int = 0) -> Tuple[int, int, List[str]]:
    """把 data/minute/backfill/{1m,5m}/YYYYMMDD.parquet 灌进 minute.db。

    ★为什么需要它：minute_backfill_astock.py 每天把缺口日补成 backfill parquet（腾讯/新浪），
      但**没有任何步骤把它写进 minute.db** —— 这正是 2026-09-15~11-25 那段的成因
      （供应商年度 zip 只到 09-14，日更 parquet 却一直在产）。
    口径：这些行的 mount 多数为 NULL（腾讯不提供），如实保留；INSERT OR IGNORE 不覆盖
      eltdx 已写入的带成交额行。
    """
    import pandas as pd

    table = "minute_1m" if freq == "1m" else "minute_5m"
    src_dir = ROOT / "data" / "minute" / "backfill" / freq
    files = sorted(src_dir.glob("*.parquet"))
    if not files:
        return 0, 0, []

    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=rw" if apply
                          else f"file:{MINUTE_DB.as_posix()}?mode=ro", uri=True, timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    if apply:
        con.execute("PRAGMA synchronous=NORMAL")
    got = ins = 0
    try:
        have = {r[0].replace("-", "") for r in con.execute(
            f"SELECT DISTINCT substr(trade_time,1,10) FROM {table}")}
        todo = [f for f in files if force or f.stem not in have]
        if limit_days:
            todo = todo[:limit_days]
        for f in todo:
            df = pd.read_parquet(f)
            if df.empty:
                continue
            got += len(df)
            if not apply:
                continue
            rows = [(r.code, r.trade_time, r.open, r.high, r.low, r.close,
                     r.volume, (None if pd.isna(r.amount) else float(r.amount)), r.source)
                    for r in df.itertuples(index=False)]
            cur = con.executemany(
                f"INSERT OR IGNORE INTO {table} "
                "(code, trade_time, open, high, low, close, volume, amount, source) "
                "VALUES (?,?,?,?,?,?,?,?,?)", rows)
            ins += len(rows)
            con.commit()
            print(f"  [{freq}] {f.stem}: {len(df):,} 行 → 累计新增 {ins:,}", flush=True)
        days = [f.stem for f in todo]
        return got, ins, [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in days]
    finally:
        con.close()


def check_fresh(max_lag_days: int = 0) -> Tuple[str, int]:
    """分钟库新鲜度：与 bars.db 最新交易日比，落后超过 max_lag_days 天即返回非 0。"""
    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=ro", uri=True)
    bar = sqlite3.connect(f"file:{BARS_DB.as_posix()}?mode=ro", uri=True)
    try:
        mx = (con.execute("SELECT MAX(trade_time) FROM minute_1m").fetchone()[0] or "")[:10]
        last = bar.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0] or ""
    finally:
        con.close()
        bar.close()
    import datetime as _dt
    try:
        lag = (_dt.date.fromisoformat(last) - _dt.date.fromisoformat(mx)).days
    except ValueError:
        return f"freshness unknown (minute={mx!r}, bars={last!r})", 1
    ok = lag <= max_lag_days
    return f"minute_1m 最新={mx} / bars 最新={last} / 落后 {lag} 天（阈值 {max_lag_days}）", (0 if ok else 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="分钟成交额补全（eltdx 通道）")
    ap.add_argument("--fill-existing", action="store_true", help="只补已有行的 amount")
    ap.add_argument("--insert-missing", action="store_true", help="同时写入缺失的分钟行")
    ap.add_argument("--agg5m", action="store_true", help="写完后把 1m 聚合成 5m 写入 minute_5m")
    ap.add_argument("--agg5m-only", action="store_true", help="不取数，只做 1m→5m 聚合")
    ap.add_argument("--force-agg", action="store_true", help="即使该日 5m 已有数据也重算")
    ap.add_argument("--days", type=int, default=1, help="取最近 N 个交易日（默认 1）")
    ap.add_argument("--ingest-backfill", action="store_true",
                    help="把 data/minute/backfill/{1m,5m} 的日 parquet 灌进 minute.db（补齐缺口日）")
    ap.add_argument("--backfill-freq", default="both", choices=["1m", "5m", "both"])
    ap.add_argument("--limit-days", type=int, default=0, help="--ingest-backfill 时最多灌几天")
    ap.add_argument("--check-fresh", type=int, default=None,
                    help="只做新鲜度检查：minute_1m 落后 bars.db 最新交易日超过 N 天则退出码 1")
    ap.add_argument("--count", type=int, default=800, help="每只取多少根（eltdx 上限 800）")
    ap.add_argument("--chunk", type=int, default=50, help="每批只数（eltdx 上限 50）")
    ap.add_argument("--codes", default="", help="限定代码（逗号分隔，带后缀）")
    ap.add_argument("--limit-codes", type=int, default=0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-seconds", type=int, default=900)
    args = ap.parse_args(argv)

    if args.check_fresh is not None and not args.ingest_backfill:
        msg, rc = check_fresh(args.check_fresh)
        print(msg)
        return rc

    if args.ingest_backfill:
        freqs = ["1m", "5m"] if args.backfill_freq == "both" else [args.backfill_freq]
        all_days: List[str] = []
        for fq in freqs:
            got, ins, days = ingest_backfill(fq, args.apply, force=args.force_agg,
                                             limit_days=args.limit_days)
            all_days.extend(days)
            print(f"[backfill {fq}] 读入 {got:,} 行 | 新增 {ins:,} 行 | {len(days)} 个交易日")
        if args.agg5m and all_days:
            n1, n5 = agg_5m(sorted(set(all_days)), args.apply, force=False)
            print(f"[5m 聚合] 1m {n1:,} 行 → 5m {n5:,} 行")
        if args.check_fresh is not None:
            msg, rc = check_fresh(args.check_fresh)
            print(msg)
            return rc
        return 0

    if not (args.fill_existing or args.insert_missing or args.agg5m or args.agg5m_only):
        ap.error("至少指定 --fill-existing / --insert-missing / --agg5m / --agg5m-only")

    days = trading_days(args.days)
    if args.agg5m_only:
        n1, n5 = agg_5m(days, args.apply, force=getattr(args, "force_agg", False))
        print(f"[5m 聚合] 1m 行 {n1:,} → 5m 行 {n5:,} | 交易日 {days} | "
              + ("已写库" if args.apply else "dry-run"))
        return 0

    codes = ([c.strip().upper() for c in args.codes.split(",") if c.strip()]
             or all_codes(args.limit_codes))
    print(f"[目标] 交易日 {days} | 代码 {len(codes)} 只 | chunk={args.chunk} | "
          f"{'APPLY' if args.apply else 'DRY-RUN'}")

    t0 = time.time()
    tot_fetched = tot_upd = tot_ins = 0
    meta: Dict[str, List] = {}          # code -> [min_ts, max_ts, rows]，供 bar_meta 用
    con = sqlite3.connect(f"file:{MINUTE_DB.as_posix()}?mode=rw" if args.apply
                          else f"file:{MINUTE_DB.as_posix()}?mode=ro", uri=True, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    try:
        for i in range(0, len(codes), args.chunk):
            if time.time() - t0 > args.max_seconds:
                print(f"⏱ 到时限 {args.max_seconds}s，停止（已处理 {i}/{len(codes)} 只）")
                break
            batch = codes[i:i + args.chunk]
            try:
                rows = fetch_bars(batch, args.count)
            except Exception as e:                                # noqa: BLE001
                print(f"  批 {i // args.chunk + 1}: 取数失败 {str(e)[:80]}")
                continue
            tot_fetched += len(rows)
            upd = ins = 0
            for r in rows:
                ts = str(r.get("datetime") or "")[:16]
                if len(ts) == 16:
                    ts += ":00"
                if not ts.startswith(tuple(days)):
                    continue
                code = norm_code(r["code"])
                amt = r.get("amount")
                vol = (float(r.get("volume") or 0.0)) * 100.0     # 手 → 股
                if args.fill_existing and args.apply:
                    cur = con.execute(
                        "UPDATE minute_1m SET amount=? WHERE code=? AND trade_time=? AND amount IS NULL",
                        (amt, code, ts))
                    upd += cur.rowcount
                if args.insert_missing and args.apply:
                    cur = con.execute(
                        "INSERT OR IGNORE INTO minute_1m "
                        "(code, trade_time, open, high, low, close, volume, amount, source) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (code, ts, r.get("open"), r.get("high"), r.get("low"), r.get("close"),
                         vol, amt, "eltdx_1m"))
                    if cur.rowcount:
                        ins += cur.rowcount
                        m = meta.get(code)
                        if m is None:
                            meta[code] = [ts, ts, 1]
                        else:
                            if ts < m[0]: m[0] = ts
                            if ts > m[1]: m[1] = ts
                            m[2] += 1
            if args.apply:
                con.commit()
            tot_upd += upd
            tot_ins += ins
            done = min(i + args.chunk, len(codes))
            print(f"  批 {i // args.chunk + 1}: {len(rows)} 根 | 补 {upd} 行 | 新增 {ins} 行 | "
                  f"{done}/{len(codes)} 只 | {time.time() - t0:.0f}s")
    finally:
        con.close()

    if args.apply:
        n_meta = upsert_bar_meta(meta, True)
        print(f"[bar_meta] 更新 {n_meta:,} 只")
        if args.agg5m:
            n1, n5 = agg_5m(days, True, force=getattr(args, "force_agg", False))
            print(f"[5m 聚合] 1m {n1:,} 行 → 5m {n5:,} 行")

    print(f"\n[汇总] 取回 {tot_fetched:,} 根 | 补 amount {tot_upd:,} 行 | 新增 {tot_ins:,} 行 | "
          f"{time.time() - t0:.0f}s" + ("" if args.apply else "（dry-run，未写库）"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

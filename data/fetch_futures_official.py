# -*- coding: utf-8 -*-
r"""data/fetch_futures_official.py — 期货/期权官方日行情落库（★2026-10-04 新增）

背景（为什么这是**真缺口**）
----------------------------
`instrument.db::instrument` 里 `IsQH`（期货）合计 **= 0**、`IsQQ`/`IsKzz` 亦为 0
（5,567 只全是 A 股正股）；全库**没有任何期货/期权表**（2026-10-04 逐库扫列确认）。
而这条线此前被归为"官方源反爬取不到"——★实测**部分证伪**：
四家交易所官网日行情文件**按日期归档，可回补历史**（2024-01-05 / 2022-03-07 / 2019-06-04 均取到），
被 412 拦死的只有**大商所（DCE）**。

上游与覆盖（★实测，2026-10-04）
------------------------------
    上期所 SHFE + 上期能源 INE —— 同一次调用（`fetch_shfe_day` 内含两个 URL）
    郑商所 CZCE · 中金所 CFFEX · 广期所 GFEX（2022-12-22 才开市）
    大商所 DCE —— 全端点 HTTP 412 JS 挑战，cnequity 归类 blocked 且**不绕过** ⇒ 如实失败
    期权带交易所公布的 `delta` / `series_implied_vol`（`implied_vol` 多为空）

产出
----
`data/cache/futures.db`
    `futures_bars`  PK `(symbol, trade_date)`
    `option_bars`   PK `(symbol, trade_date)`
    ★列由**首个返回的 DataFrame 动态建表**（`_ddl_sync`），后续出现新列自动 `ALTER TABLE ADD COLUMN`
      —— 交易所字段会演进，硬编码列清单会在某天静默丢列。
    `_ingest_log`   每次运行的成功/失败交易所与行数（上游部分失败要留痕，不能只写成功的）

单位（cnequity 契约）：价/结算价=元；volume=手；amount=元（成交额）；open_interest=手。

用法
----
    python data/fetch_futures_official.py                    # 增量（自动窗口 ≤10 个交易日）
    python data/fetch_futures_official.py --start 2026-01-02 --end 2026-09-30
    python data/fetch_futures_official.py --full             # 自 2002-01-07 起（★小时级，后台跑）
    python data/fetch_futures_official.py --stats
    python data/fetch_futures_official.py --dry-run

★安全：非交易日**不发请求**（读 `sector.db::trading_calendar`）。上游对非交易日会抛错并触发
  300s 熔断，白白拖慢整条链；直接跳过是既省时又不打扰上游的做法。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import cnequity_source as CS                                       # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

DB_DEFAULT = "data/cache/futures.db"
FULL_START = "2002-01-07"        # SHFE 日行情最早（cnequity registry 声明）
_TABLES = (("futures", "futures_bars"), ("options", "option_bars"))


# ------------------------------------------------------------------ 工具

def _db_path() -> Path:
    p = Path(DB_DEFAULT)
    return p if p.is_absolute() else BASE / p


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.execute("""CREATE TABLE IF NOT EXISTS _ingest_log (
        run_at TEXT, trade_date TEXT, kind TEXT, rows INTEGER,
        ok_exchanges TEXT, failures TEXT)""")
    return con


def _existing_cols(con: sqlite3.Connection, table: str) -> list[str]:
    try:
        return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
    except sqlite3.OperationalError:
        return []


def _ddl_sync(con: sqlite3.Connection, table: str, cols: list[str],
              pk: tuple[str, ...]) -> list[str]:
    """按 DataFrame 的列动态建表 / 补列。返回最终列顺序（含主键列，去重保序）。"""
    cols = list(dict.fromkeys(cols))
    have = _existing_cols(con, table)
    if not have:
        defs = []
        for c in cols:
            defs.append(f'"{c}" {"TEXT" if c in pk else "REAL"}')
        con.execute(f'CREATE TABLE "{table}" ({", ".join(defs)}, '
                    f'PRIMARY KEY ({", ".join(chr(34) + c + chr(34) for c in pk)}))')
    else:
        for c in cols:
            if c not in have:
                con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" REAL')
    con.execute(f'CREATE INDEX IF NOT EXISTS "idx_{table}_date" ON "{table}" (trade_date)')
    return cols


def _trading_days(start: dt.date, end: dt.date) -> list[dt.date]:
    """读 sector.db::trading_calendar 的**真正交易日**（只读）；读不到返回 []。

    ★踩坑（2026-10-04 实测抓出）：`trading_calendar` 是**日历表**（每天一行），
    必须 `WHERE is_trading_day=1`。漏了这个过滤会把**中秋（2026-09-25）与周末**也当成交易日去请求，
    上游对非交易日抛错并触发 300s 熔断 —— 白白拖慢链条，还会污染失败统计。
    """
    p = BASE / "data" / "cache" / "sector.db"
    if not p.exists():
        return []
    sqls = ["SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day=1",
            "SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day='1'",
            "SELECT DISTINCT date FROM trading_calendar"]
    rows: list = []
    try:
        con = connect_ro(p)
        try:
            for sql in sqls:
                try:
                    rows = [r[0] for r in con.execute(sql)]
                    if rows:
                        break
                except sqlite3.OperationalError:
                    continue
        finally:
            con.close()
    except Exception:                                          # noqa: BLE001
        return []
    out = []
    for raw in rows:
        s = str(raw).strip()
        d = None
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                d = dt.datetime.strptime(s, fmt).date()
                break
            except ValueError:
                continue
        if d and start <= d <= end:
            out.append(d)
    return sorted(set(out))


def _write(con: sqlite3.Connection, table: str, df, pk: tuple[str, ...]) -> int:
    if df is None or len(df) == 0:
        return 0
    cols = list(df.columns)
    _ddl_sync(con, table, cols, pk)
    payload = [tuple(None if _isna(v) else v for v in rec)
               for rec in df.itertuples(index=False, name=None)]
    con.executemany(
        f'INSERT OR REPLACE INTO "{table}" ({", ".join(chr(34)+c+chr(34) for c in cols)}) '
        f'VALUES ({", ".join("?" * len(cols))})', payload)
    con.commit()
    return len(payload)


def _isna(v) -> bool:
    try:
        import pandas as pd
        return bool(pd.isna(v))
    except Exception:                                          # noqa: BLE001
        return v is None


def _normalize(df):
    """日期列 → ISO 字符串（SQLite 好比较）；其余保持原样。"""
    if df is None or len(df) == 0:
        return df
    df = df.copy()
    for c in ("trade_date",):
        if c in df.columns:
            df[c] = df[c].astype(str).str[:10]
    for c in ("open", "high", "low", "close", "settle", "pre_settle", "volume", "amount",
              "open_interest", "oi_change", "exercise_volume", "strike"):
        if c in df.columns:
            df[c] = df[c].astype("float64")
    return df


def stats(con: sqlite3.Connection) -> None:
    print("[统计] 实测时间 %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    for _kind, table in _TABLES:
        try:
            n, mn, mx, ns = con.execute(
                f'SELECT COUNT(*), MIN(trade_date), MAX(trade_date), '
                f'COUNT(DISTINCT symbol) FROM "{table}"').fetchone()
        except sqlite3.OperationalError:
            print(f"  {table}: 表不存在")
            continue
        print(f"  {table}: 行={n} 区间={mn}~{mx} 合约数={ns}")
        for ex, c, a, b in con.execute(
                f'SELECT exchange, COUNT(*), MIN(trade_date), MAX(trade_date) '
                f'FROM "{table}" GROUP BY exchange ORDER BY exchange'):
            print(f"      {ex}: {c} 行 {a}~{b}")
    print("  [近 5 次采集]")
    for r in con.execute("SELECT run_at, trade_date, kind, rows, ok_exchanges, failures "
                         "FROM _ingest_log ORDER BY run_at DESC LIMIT 5"):
        print("   ", r)


def main() -> int:
    ap = argparse.ArgumentParser(description="期货/期权官方日行情落库（cnequity → futures.db）")
    ap.add_argument("--full", action="store_true", help=f"自 {FULL_START} 起（★小时级）")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--max-days", type=int, default=10,
                    help="自动窗口最多覆盖多少个交易日（默认 10；--full/显式 --start 不截断）")
    ap.add_argument("--sleep", type=float, default=0.2)
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    con = _conn()
    try:
        if args.stats:
            stats(con)
            return 0

        latest = CS.latest_closed_trade_date()
        end = dt.date.fromisoformat(args.end) if args.end else (
            dt.date.fromisoformat(latest) if latest else dt.date.today())
        try:
            dmax = con.execute('SELECT MAX(trade_date) FROM futures_bars').fetchone()[0]
        except sqlite3.OperationalError:
            dmax = None
        if args.start:
            start = dt.date.fromisoformat(args.start)
        elif args.full:
            start = dt.date.fromisoformat(FULL_START)
        elif dmax:
            start = dt.date.fromisoformat(str(dmax))
        else:
            start = end - dt.timedelta(days=14)

        days = _trading_days(start, end)
        if not days:
            print("[警告] 交易日历读不到或该区间无交易日 → 退化为逐日历日（会打扰上游，慎用）")
            days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]

        capped = False
        if (not args.start) and (not args.full) and args.max_days > 0 and len(days) > args.max_days:
            days = days[-args.max_days:]
            capped = True
        print(f"[计划] {days[0]} → {days[-1]}，共 {len(days)} 个交易日"
              f"{'（★已按 --max-days 截断）' if capped else ''}，间隔 {args.sleep}s")
        print(f"[取数] cnequity={CS.cnequity_version()} 状态={CS.state()}")

        t0 = time.time()
        tot_f = tot_o = 0
        fail_hist: list[str] = []
        for i, day in enumerate(days, 1):
            f, o = CS.futures_official(day)
            nf = 0 if args.dry_run else _write(con, "futures_bars", _normalize(f), ("symbol", "trade_date"))
            no = 0 if args.dry_run else _write(con, "option_bars", _normalize(o), ("symbol", "trade_date"))
            tot_f += (0 if f is None else len(f)) if args.dry_run else nf
            tot_o += (0 if o is None else len(o)) if args.dry_run else no
            fails = (f.attrs.get("failures") if f is not None else None) or {}
            okex = sorted({str(x) for x in (f["exchange_official"].unique() if f is not None and len(f) else [])})
            tag = " ".join(f"{k.split('.')[-1]}:{str(v)[:28]}" for k, v in fails.items())
            if tag:
                fail_hist.append(f"{day} {tag}")
            print(f"  [{i}/{len(days)}] {day} 期货 {0 if f is None else len(f):>5} 行 / "
                  f"期权 {0 if o is None else len(o):>6} 行  所={','.join(okex) or '无'}"
                  f"{'  ⚠ ' + tag if tag else ''}")
            con.execute("INSERT INTO _ingest_log VALUES (?,?,?,?,?,?)",
                        (dt.datetime.now().isoformat(timespec="seconds"), day.isoformat(),
                         "futures+options", nf + no, ",".join(okex),
                         "; ".join(f"{k}={str(v)[:80]}" for k, v in fails.items())))
            con.commit()
            if args.sleep:
                time.sleep(args.sleep)

        print(f"[耗时] {time.time()-t0:.1f}s")
        if fail_hist:
            print(f"[警告] {len(fail_hist)} 个交易日有交易所失败（DCE 恒为 412，属已知上游阻断）："
                  f"{'; '.join(fail_hist[:3])}{' …' if len(fail_hist) > 3 else ''}")
        for _kind, table in _TABLES:
            try:
                n, mn, mx = con.execute(
                    f'SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM "{table}"').fetchone()
                print(f"[结果] {table}: 本次 {tot_f if table.startswith('fut') else tot_o} 行，"
                      f"库内 total={n} 区间={mn}~{mx}")
            except sqlite3.OperationalError:
                pass
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

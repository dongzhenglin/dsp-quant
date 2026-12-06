# -*- coding: utf-8 -*-
r"""data/fetch_block_trade.py — 大宗交易落库（★2026-10-04 新增）

背景（为什么这是**真缺口**）
----------------------------
2026-10-04 逐库扫列确认：DSHQuant **没有任何大宗交易表**（全仓唯一提及是
`data/build_unified_db.py:150` docstring 里的 "…lhb/gdhs/shebao/rzrq/**dzjy**"，无实现）。
大宗交易是"机构/大资金折价换手"的直接观测口，折溢价率本身是信号。

上游与覆盖（★实测，2026-10-04）
------------------------------
    上交所 `query.sse.com.cn`（`sqlId=COMMON_SSE_XXPL_JYXXPL_DZJYXX_L_1`）—— **可用**
    深交所 `www.szse.cn/api/report/ShowReport?CATALOGID=1265` —— 本轮实测 `curl (52) Empty reply`（WAF）
    ⇒ 本源目前**只覆盖沪市**，Z 深市行缺失；`_ingest_log` 会把失败交易所如实留痕。
★**可回补历史**（实测 2026-09-30 = 17 行 / 2024-01-05 = 24 行 / 2019-06-04 = 11 行，均 ~1s），
  与"快照式不可回补"的两融/龙虎榜不同 —— 所以本表值得建**长历史**。

产出
----
`data/cache/block_trade.db::block_trade_daily`
    PK `(trade_date, symbol, price, volume, amount)`
    ★**主键为什么不是 `(symbol, trade_date)`**：大宗交易**同一标的同一天可以有多笔**
      （实测 2026-09-30：沪市 27 笔 / 只有 17 只标的 ⇒ 18 行属于重复标的）。
      用 `(symbol, trade_date)` 当主键会**静默丢一半数据**。
      取 `(trade_date, symbol, price, volume, amount)` 后：**不同笔保留**、**完全相同的笔合并为 1**
      （实测当天 27 笔 → 26 个键，即有 1 组完全相同的记录；信息量相同，已在 `_ingest_log.dup_exact` 留痕）。
    列：symbol(带后缀) / code(6位) / trade_date / price(元) / volume(股) / amount(元) /
        premium_ratio(折溢价率＝block_price/当日收盘−1；**本地算**，见下) / source / updated_at

★`premium_ratio` 是**本地派生**：交易所逐笔接口不带该列（合并接口才带，但那个会按标的去重、丢掉逐笔）。
  口径 = 大宗成交价 ÷ `bars.db::daily_bar` 当日 `adjust='none'` 收盘 − 1；**收盘缺失时留 NULL**（不猜）。
  这与"只存上游原始字段"的纪律一致：派生列标 `premium_source` 以示区别。
"

用法
----
    python data/fetch_block_trade.py                     # 增量（自动窗口 ≤10 个交易日）
    python data/fetch_block_trade.py --start 2018-01-01 --end 2026-09-30   # 长历史（~1s/日）
    python data/fetch_block_trade.py --stats / --dry-run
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

DB_DEFAULT = "data/cache/block_trade.db"
TABLE = "block_trade_daily"
PK = ("trade_date", "symbol", "price", "volume", "amount")
COLS = ("symbol", "code", "trade_date", "price", "volume", "amount",
        "premium_ratio", "premium_source", "source", "updated_at")


def _conn() -> sqlite3.Connection:
    p = BASE / DB_DEFAULT
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.execute(f'''CREATE TABLE IF NOT EXISTS {TABLE} (
        symbol TEXT, code TEXT, trade_date TEXT NOT NULL,
        price REAL, volume REAL, amount REAL,
        premium_ratio REAL, premium_source TEXT,
        source TEXT, updated_at TEXT,
        PRIMARY KEY (trade_date, symbol, price, volume, amount))''')
    con.execute(f'CREATE INDEX IF NOT EXISTS idx_{TABLE}_date ON {TABLE} (trade_date)')
    con.execute(f'CREATE INDEX IF NOT EXISTS idx_{TABLE}_code ON {TABLE} (code, trade_date)')
    # 列迁移：早期版本建的 `(symbol, trade_date)` 主键表无法原地改主键 → 检测并重建空表
    try:
        pk = [r[1] for r in con.execute(f'PRAGMA table_info({TABLE})') if r[5]]
        if "premium_source" not in [r[1] for r in con.execute(f'PRAGMA table_info({TABLE})')]:
            con.execute(f'ALTER TABLE {TABLE} ADD COLUMN premium_source TEXT')
        if sorted(pk) != sorted(PK):
            have = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
            print(f"[迁移] {TABLE} 旧主键 {pk} ≠ {list(PK)}（现有 {have} 行）——"
                  f"按新主键重建（旧行保留为 {TABLE}_pk_migrate_bak）")
            con.execute(f"ALTER TABLE {TABLE} RENAME TO {TABLE}_pk_migrate_bak")
            con.execute(f'''CREATE TABLE {TABLE} (
                symbol TEXT, code TEXT, trade_date TEXT NOT NULL,
                price REAL, volume REAL, amount REAL,
                premium_ratio REAL, premium_source TEXT,
                source TEXT, updated_at TEXT,
                PRIMARY KEY (trade_date, symbol, price, volume, amount))''')
    except sqlite3.OperationalError:
        pass
    con.execute("""CREATE TABLE IF NOT EXISTS _ingest_log (
        run_at TEXT, trade_date TEXT, rows INTEGER, ok_exchanges TEXT, failures TEXT,
        dup_exact INTEGER)""")
    try:
        if "dup_exact" not in [r[1] for r in con.execute("PRAGMA table_info(_ingest_log)")]:
            con.execute("ALTER TABLE _ingest_log ADD COLUMN dup_exact INTEGER")
    except sqlite3.OperationalError:
        pass
    con.commit()
    return con


def _trading_days(start: dt.date, end: dt.date) -> list[dt.date]:
    p = BASE / "data" / "cache" / "sector.db"
    if not p.exists():
        return []
    rows: list = []
    try:
        con = connect_ro(p)
        try:
            for sql in ("SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day=1",
                        "SELECT DISTINCT date FROM trading_calendar"):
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


def _closes(day: dt.date) -> dict:
    """当日 `bars.db::daily_bar`（adjust='none'）收盘价 → {symbol: close}，用于本地算折溢价率。

    只读；读不到返回空 dict（则 premium_ratio 全部留 NULL，**不猜**）。
    ★bars.db 的 code 就是 `'600519.SH'` 带后缀格式，与 cnequity 的 symbol 同构，可直接 join。
    """
    p = BASE / "data" / "cache" / "bars.db"
    if not p.exists():
        return {}
    try:
        con = connect_ro(p)
        try:
            rows = con.execute(
                "SELECT code, close FROM daily_bar WHERE date=? AND adjust='none'",
                (day.isoformat(),)).fetchall()
        finally:
            con.close()
        return {str(k): float(v) for k, v in rows if v}
    except Exception:                                          # noqa: BLE001
        return {}


def _write(con: sqlite3.Connection, df, day: dt.date) -> tuple[int, int]:
    """返回 (写入行数, 完全相同被合并的笔数)。"""
    if df is None or len(df) == 0:
        return 0, 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    closes = _closes(day)
    seen: set = set()
    payload, dup = [], 0
    for rec in df.to_dict("records"):
        sym = str(rec.get("symbol") or "")
        if not sym:
            continue
        price, vol, amt = _f(rec.get("price")), _f(rec.get("volume")), _f(rec.get("amount"))
        key = (str(rec.get("trade_date") or day)[:10], sym, price, vol, amt)
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        close = closes.get(sym)
        prem = (price / close - 1.0) if (close and price) else None
        payload.append((
            sym, sym.split(".")[0], key[0], price, vol, amt,
            prem, "derived:block_price/daily_bar.close(none)" if prem is not None else None,
            "cnequity:exchange:block_trades", now))
    if not payload:
        return 0, dup
    con.executemany(
        f'INSERT OR REPLACE INTO {TABLE} ({", ".join(COLS)}) '
        f'VALUES ({", ".join("?" * len(COLS))})', payload)
    con.commit()
    return len(payload), dup


def _f(v):
    try:
        import pandas as pd
        return None if v is None or pd.isna(v) else float(v)
    except Exception:                                          # noqa: BLE001
        return None


def stats(con: sqlite3.Connection) -> None:
    print("[统计] 实测时间 %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    try:
        n, mn, mx, nc = con.execute(
            f"SELECT COUNT(*), MIN(trade_date), MAX(trade_date), COUNT(DISTINCT code) "
            f"FROM {TABLE}").fetchone()
    except sqlite3.OperationalError:
        print("  表不存在")
        return
    print(f"  合计 行={n} 区间={mn}~{mx} 标的={nc}")
    for y, r, d, s in con.execute(
            f"SELECT substr(trade_date,1,4) y, COUNT(*), COUNT(DISTINCT trade_date), "
            f"COUNT(DISTINCT code) FROM {TABLE} GROUP BY y ORDER BY y"):
        print(f"  {y}: {r} 行 / {d} 个交易日 / {s} 只")
    print("  [近 5 次采集]")
    for r in con.execute("SELECT run_at, trade_date, rows, ok_exchanges, failures "
                         "FROM _ingest_log ORDER BY run_at DESC LIMIT 5"):
        print("   ", r)


def main() -> int:
    ap = argparse.ArgumentParser(description="大宗交易落库（cnequity → block_trade.db）")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--max-days", type=int, default=10)
    ap.add_argument("--fill-gaps", action="store_true",
                    help="只补库内**缺的那些交易日**（★上游 SSE 会 30s 超时返 0 行，"
                         "增量模式从 max(date) 起跑会永久跳过中间的洞 ⇒ 补洞必须显式跑这个）")
    ap.add_argument("--timeout", type=float, default=8.0,
                    help="单请求超时秒数（默认 8；cnequity 缺省 30s。沪市接口约 1/5 的日子硬超时，"
                         "30s 会把长回补拖成几小时；超时的日子记为失败，由 --fill-gaps 事后重试）")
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
            dmax = con.execute(f"SELECT MAX(trade_date) FROM {TABLE}").fetchone()[0]
        except sqlite3.OperationalError:
            dmax = None
        start = (dt.date.fromisoformat(args.start) if args.start
                 else dt.date.fromisoformat(str(dmax)) if dmax
                 else end - dt.timedelta(days=14))
        days = _trading_days(start, end) or [
            start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        if args.fill_gaps:
            have = {str(r[0])[:10] for r in con.execute(f"SELECT DISTINCT trade_date FROM {TABLE}")}
            before = len(days)
            days = [d for d in days if d.isoformat() not in have]
            print(f"[补缺口] 区间内 {before} 个交易日，库内已有 {before - len(days)} 天 → 待补 {len(days)} 天")
            # ★2026-10-04 B3 修复（MEDIUM）：区间内**无缺口**时（`--fill-gaps` 最常见的用法 ——
            #   一次"今天没活干"的补洞调用）原代码继续往下走，旧 `:265` 无条件索引 `days[0]`
            #   ⇒ `IndexError: list index out of range` + 非 0 退出码，被 runner 记成"失败"。
            #   那会掩盖真实失败（假红灯训练使用者忽略告警）。此处**早返回 0**：
            #   无缺口就是正常结束，不该有活干也不需要请求上游。
            if not days:
                print("[补缺口] 区间内无缺口 → 无需补，正常退出（exit 0）")
                return 0
        capped = False
        if (not args.start) and args.max_days > 0 and len(days) > args.max_days:
            days = days[-args.max_days:]
            capped = True
        print(f"[计划] {days[0]} → {days[-1]}，{len(days)} 个交易日"
              f"{'（★已按 --max-days 截断）' if capped else ''}")
        t0, total, dup_tot = time.time(), 0, 0
        # ★逐所熔断：深交所本机实测 100% 失败（WAF），每试一次都要等超时；
        #   长回补时连续失败 CEIL 次就把该所剔掉（本 run 内不再试），末期如实写进日志。
        CEIL = 3
        active = ["sse", "szse"]
        consecutive = {"sse": 0, "szse": 0}
        skipped = set()
        for i, day in enumerate(days, 1):
            df = CS.exchange_block_trades(day, exchanges=[e for e in active if e not in skipped],
                                         timeout=args.timeout)
            fails = (df.attrs.get("failures") if df is not None else None) or {}
            covered = (df.attrs.get("covered") if df is not None else None) or []
            for ex in ("sse", "szse"):
                if ex in skipped:
                    continue
                if ex in fails:
                    consecutive[ex] += 1
                    if consecutive[ex] >= CEIL:
                        skipped.add(ex)
                        print(f"      ⚡ {ex} 连续失败 {CEIL} 次 → 本 run 熔断（不再请求，省超时）")
                elif ex in covered:
                    consecutive[ex] = 0
                # ex 既不在 fails 也不在 covered ⇒ 本日信息缺失（例如整日返回空帧）→ **不重置**计数器
            if args.dry_run:
                n, dup = (0 if df is None else len(df)), 0
            else:
                n, dup = _write(con, df, day)
            total += n
            dup_tot += dup
            print(f"  [{i}/{len(days)}] {day} → {0 if df is None else len(df):>3} 笔 / 入 {n} 行"
                  f"  所={','.join(covered) or '无'}"
                  f"{'  合并完全相同 ' + str(dup) + ' 笔' if dup else ''}"
                  f"{'  ⚠ ' + '; '.join(f'{k}:{str(v)[:26]}' for k, v in fails.items()) if fails else ''}")
            con.execute("INSERT INTO _ingest_log VALUES (?,?,?,?,?,?)",
                        (dt.datetime.now().isoformat(timespec="seconds"), day.isoformat(),
                         n, ",".join(covered), "; ".join(f"{k}={str(v)[:80]}" for k, v in fails.items()),
                         dup))
            con.commit()
            if args.sleep:
                time.sleep(args.sleep)
        print(f"[耗时] {time.time()-t0:.1f}s"
              + (f" | 本 run 熔断的交易所：{sorted(skipped)}（可用 --fill-gaps 稍后重试）" if skipped else ""))
        if dup_tot:
            print(f"[说明] 共 {dup_tot} 笔因**完全相同**（同标的同日同价同量同额）被合并 —— 信息量相同")
        n, mn, mx = con.execute(
            f"SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM {TABLE}").fetchone()
        print(f"[结果] 本次={total} rows={total} 库内 total={n} 区间={mn}~{mx}")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

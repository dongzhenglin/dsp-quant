# -*- coding: utf-8 -*-
r"""data/fetch_trading_status.py — 交易状态 / 停牌落库（★2026-10-04 新增）

★★先说清楚**这张表不做什么**（避免与既有资产重复）
--------------------------------------------------
建表前先做了覆盖度实测（2026-10-04，逐库扫列 + 逐年统计）：

    历史 **ST**：`bars.db::daily_bar.is_st`（qfq 档 2016-2026 逐年 `NULL=0`，如 2021 年 20,529 行 ST）
             与 `valuation.db::valuation_daily.is_st`（2006-2026 逐年 `NULL=0`）**都已存在且完全填充**。
    ⇒ **本表不重建 ST**。ST 请继续用那两条链（它们是 baostock/akshare 口径，且已被因子/回测消费）。

    真正缺的是**停牌 / 交易状态**这条轴：全库扫列结果 —— **没有任何一张表有
    `suspended` / `tradestatus` / `halt` 列**（只有 3 张表有 `is_st`：bars.daily_bar、
    bars_incr.daily_bar、valuation.valuation_daily）。
    而"某票某日到底停没停牌"是回测里必须显式建模的东西：**缺一根 bar ≠ 停牌**
    （也可能是未上市/已退市/上游覆盖缺口），把三者混同会让持有期收益算错。

产出
----
`data/cache/trading_status.db::trading_status_daily`
    PK `(symbol, trade_date)`
    列：symbol(带后缀) / code(6位) / trade_date / is_trading(0/1) /
        status(normal/suspended/…) / risk_warning(0/1) / source / updated_at

两条通道（**默认只走官方，历史必须显式要**）
------------------------------------------
1. **交易所官方快照**（默认，`--official`）：`CS.trading_status()`，约 1~3s。
   ★只给**当日**（本地无历史可回补）；★本轮实测**只有沪市**（深交所 WAF `curl (52)`）⇒
   `_ingest_log` 如实记录失败交易所。这是"前向累积"通道：**漏一天即该日永久缺口**。
2. **baostock 历史**（`--history`，显式）：`CS.baostock_st_history()`，可回补任意区间。
   ★成本实测 ≈ **1.1s/票年**，且**批次之间有 120s rest** ⇒ 全市场×多年 **不可行**（小时~天级）。
   故必须 `--limit`（默认 60 只，取 `settings.universe_files` 的股票池）限定规模。

用法
----
    python data/fetch_trading_status.py                       # 官方快照（一键更新里的 writer 语义）
    python data/fetch_trading_status.py --history --start 2026-01-01 --end 2026-09-30 --limit 60
    python data/fetch_trading_status.py --stats / --dry-run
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

DB_DEFAULT = "data/cache/trading_status.db"
TABLE = "trading_status_daily"
COLS = ("symbol", "code", "trade_date", "is_trading", "status",
        "risk_warning", "source", "updated_at")


def _conn() -> sqlite3.Connection:
    p = BASE / DB_DEFAULT
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.execute(f'''CREATE TABLE IF NOT EXISTS {TABLE} (
        symbol TEXT, code TEXT, trade_date TEXT,
        is_trading INTEGER, status TEXT, risk_warning INTEGER,
        source TEXT, updated_at TEXT, PRIMARY KEY (symbol, trade_date))''')
    con.execute(f'CREATE INDEX IF NOT EXISTS idx_{TABLE}_date ON {TABLE} (trade_date)')
    con.execute(f'CREATE INDEX IF NOT EXISTS idx_{TABLE}_code ON {TABLE} (code, trade_date)')
    con.execute("""CREATE TABLE IF NOT EXISTS _ingest_log (
        run_at TEXT, trade_date TEXT, mode TEXT, rows INTEGER,
        covered_exchanges TEXT, failures TEXT)""")
    con.commit()
    return con


def _universe(limit: int, pool_file: str = "") -> list[str]:
    """取股票池（默认 `data/hs300_codes.txt` → `minute_priority_codes.txt` → `all_codes.txt`），补交易所后缀。

    ★2026-10-04 新增 `pool_file` 形参（配合 CLI `--pool-file`）：
      原实现**只能**按上面三个固定文件名找，而实际存在的只有 `hs300_codes.txt`（**300 只**）
      ⇒ `--history` 的**历史回补池被锁死在 300 只**；超出池的分片会直接报
      `[失败] 历史模式需要股票池：--codes 或 data/hs300_codes.txt`（实测 offset≥240 起全失败，
      白跑）。而且 `--codes` 走命令行有长度上限（全市场 5,900 只 ≈ 47 KB > Windows 32 KB 限制）
      ⇒ 必须有一条"**用文件给全市场池**"的路。默认行为完全不变（不传 `--pool-file` 时按原顺序找）。
    """
    names = (pool_file,) if pool_file else ("hs300_codes.txt", "minute_priority_codes.txt", "all_codes.txt")
    for name in names:
        p = BASE / "data" / name
        if not p.exists():
            continue
        out = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            tok = line.strip().split(",")[0].split()[0] if line.strip() else ""
            if not tok or tok.startswith("#"):
                continue
            c = tok.strip().upper()
            for suf in (".SH", ".SZ", ".BJ"):
                if c.endswith(suf):
                    c = c[:-3]
                    break
            for pre in ("SH", "SZ", "BJ"):
                if c.startswith(pre):
                    c = c[2:]
                    break
            if c.isdigit() and len(c) == 6:
                mk = "SH" if c[0] in "69" else ("BJ" if c[0] in "48" or c.startswith("92") else "SZ")
                out.append(f"{c}.{mk}")
        if out:
            return out[:limit] if limit and limit > 0 else out
    return []


def _records(df) -> list[dict]:
    """polars / pandas DataFrame → list[dict]。

    ★踩坑（2026-10-04 实测抓出）：两条通道返回的**不是同一种 DataFrame** ——
    官方通道 `CS.trading_status()` 走 `_df()` 转成 **pandas**，而
    `CS.baostock_st_history()` 直接返回 **polars**。写死 `df.to_dict("records")`
    在 polars 上会 `TypeError: DataFrame.to_dict() takes 1 positional argument but 2 were given`。
    这里统一收口，避免"换个通道就崩"。
    """
    if hasattr(df, "to_dicts"):        # polars
        return df.to_dicts()
    if hasattr(df, "to_dict"):         # pandas
        return df.to_dict("records")
    return list(df or [])


OFFICIAL_SOURCE = "cnequity:exchange:trading_status"
HISTORY_SOURCE = "cnequity:baostock:st_history"


def _write(con: sqlite3.Connection, df, source: str) -> tuple[int, int]:
    """落库；返回 (写入行数, 因**源优先级**被保护而跳过的行数)。

    ★★源优先级（2026-10-04 实测抓出的静默覆盖）：官方快照与 baostock 历史**都会覆盖同一天**
    （两者都含 2026-09-30），而 PK 是 `(symbol, trade_date)` ⇒ 后写的把先写的**静默盖掉**
    （实测官方行数从 **2,320 → 2,211**，丢了 109 行 —— 因为 `source` 列也被改写，
    数据看起来"完整"，只有对比两次计数才看得出来）。
    规则：**交易所官方口径优先**（`is_trading` / `risk_warning` 上交易所是一手权威），
    历史通道写入时**跳过已被官方占用的键**，并把跳过数如实返回。
    """
    if df is None or len(df) == 0:
        return 0, 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    protected: set[tuple[str, str]] = set()
    if source != OFFICIAL_SOURCE:
        protected = {(str(r[0]), str(r[1])[:10]) for r in con.execute(
            f"SELECT symbol, trade_date FROM {TABLE} WHERE source = ?", (OFFICIAL_SOURCE,))}
    payload = []
    skipped = 0
    for rec in _records(df):
        sym = str(rec.get("symbol") or "")
        if not sym:
            continue
        key = (sym, str(rec.get("trade_date") or "")[:10])
        if key in protected:
            skipped += 1
            continue
        payload.append((
            sym, sym.split(".")[0], key[1],
            int(bool(rec.get("is_trading"))) if rec.get("is_trading") is not None else None,
            str(rec.get("status") or "") or None,
            int(bool(rec.get("risk_warning"))) if rec.get("risk_warning") is not None else None,
            source, now))
    if not payload:
        return 0, skipped
    con.executemany(
        f'INSERT OR REPLACE INTO {TABLE} ({", ".join(COLS)}) '
        f'VALUES ({", ".join("?" * len(COLS))})', payload)
    con.commit()
    return len(payload), skipped


def stats(con: sqlite3.Connection) -> None:
    print("[统计] 实测时间 %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    try:
        n, mn, mx, ns = con.execute(
            f"SELECT COUNT(*), MIN(trade_date), MAX(trade_date), COUNT(DISTINCT symbol) "
            f"FROM {TABLE}").fetchone()
    except sqlite3.OperationalError:
        print("  表不存在"); return
    print(f"  合计 行={n} 区间={mn}~{mx} 标的={ns}")
    print("  按 source / 停牌分布：")
    for s, c, susp, rw in con.execute(
            f"SELECT source, COUNT(*), SUM(is_trading=0), SUM(risk_warning=1) "
            f"FROM {TABLE} GROUP BY source"):
        print(f"    {s}: {c} 行 | is_trading=0（停牌）{susp or 0} | risk_warning=1（ST）{rw or 0}")
    for y, c, d, s in con.execute(
            f"SELECT substr(trade_date,1,4) y, COUNT(*), COUNT(DISTINCT trade_date), "
            f"COUNT(DISTINCT symbol) FROM {TABLE} GROUP BY y ORDER BY y"):
        print(f"    {y}: {c} 行 / {d} 个交易日 / {s} 只")
    print("  [近 5 次采集]")
    for r in con.execute("SELECT run_at, trade_date, mode, rows, covered_exchanges, failures "
                         "FROM _ingest_log ORDER BY run_at DESC LIMIT 5"):
        print("   ", r)


def main() -> int:
    ap = argparse.ArgumentParser(description="交易状态/停牌落库（cnequity → trading_status.db）")
    ap.add_argument("--official", action="store_true", help="只取交易所官方当日快照（默认行为）")
    ap.add_argument("--history", action="store_true", help="baostock 历史回补（★慢，需 --limit）")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--limit", type=int, default=60, help="历史模式的股票数上限（默认 60）")
    ap.add_argument("--offset", type=int, default=0,
                    help="★分片起点：从股票池的第 N 只开始取 `--limit` 只。"
                         "历史通道必须**分片推进**（baostock 单批 20 只 + 批次间 rest 120s，"
                         "一次 60 只实测会卡在 per-symbol 重试），"
                         "故用 `--offset 0,20,40,...` 逐片补，每片独立成 run、可断点续跑。")
    ap.add_argument("--codes", default="", help="显式代码（逗号分隔，覆盖 --limit/--offset 池）")
    ap.add_argument("--pool-file", default="",
                    help="★2026-10-04 新增：指定池文件名（相对 data/，如 all_codes.txt）。"
                         "不传＝按 hs300_codes.txt → minute_priority_codes.txt → all_codes.txt 顺序找。"
                         "★为什么需要：默认池只有 hs300（300 只），全市场 `--codes` 又会撞命令行长度上限"
                         "（5,900 只 ≈ 47 KB > Windows 32 KB）⇒ 用文件给全市场池是唯一可行路径。")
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
        rows_total = 0

        # ---------------- 通道 1：官方当日快照（默认） ----------------
        if not args.history or args.official:
            df = CS.trading_status(None, end)
            fails = (df.attrs.get("failures") if df is not None else None) or {}
            covered = (df.attrs.get("covered") if df is not None else None) or []
            n, _sk = ((0 if df is None else len(df)), 0) if args.dry_run else _write(
                con, df, OFFICIAL_SOURCE)
            rows_total += n
            print(f"[官方] {end} → {0 if df is None else len(df)} 行 / 入 {n} 行 "
                  f"所={','.join(covered) or '无'}"
                  f"{'  ⚠ ' + '; '.join(f'{k}:{str(v)[:40]}' for k, v in fails.items()) if fails else ''}")
            con.execute("INSERT INTO _ingest_log VALUES (?,?,?,?,?,?)",
                        (dt.datetime.now().isoformat(timespec="seconds"), end.isoformat(),
                         "official", n, ",".join(covered),
                         "; ".join(f"{k}={str(v)[:80]}" for k, v in fails.items())))
            con.commit()
            if not args.history:
                n2, mn, mx = con.execute(
                    f"SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM {TABLE}").fetchone()
                print(f"[结果] 本次={rows_total} total={n2} 区间={mn}~{mx}")
                return 0

        # ---------------- 通道 2：baostock 历史回补（显式） ----------------
        codes = ([c.strip() for c in args.codes.split(",") if c.strip()]
                 if args.codes else _universe(args.offset + args.limit, args.pool_file)[args.offset:])
        if not codes:
            print("[失败] 历史模式需要股票池：--codes / --pool-file 或 data/hs300_codes.txt")
            return 1
        print(f"[分片] 池内第 {args.offset}~{args.offset + len(codes) - 1} 只"
              f"（共 {args.offset + len(codes)} 只取到末位）→ 本片 {len(codes)} 只")
        start = dt.date.fromisoformat(args.start) if args.start else end - dt.timedelta(days=180)
        print(f"[历史] baostock {start} → {end}，{len(codes)} 只"
              f"（★约 1.1s/票年 + 批次间 rest 120s，慢是正常的）")
        t0 = time.time()
        out = CS.baostock_st_history(codes, start, end)
        if not out:
            print(f"[失败] baostock 历史返回空：{CS._LAST_ERR.get('baostock_st_history', '未知')}")
            return 1
        df, missing = out
        n, skipped = (0, 0) if args.dry_run else _write(con, df, HISTORY_SOURCE)
        rows_total += n
        print(f"[历史] {0 if df is None else len(df)} 行 / 入 {n} 行"
              + (f"（★{skipped} 行被**官方口径优先**跳过，未覆盖官方行）" if skipped else "")
              + f"，缺 {len(missing or [])} 只，{time.time()-t0:.1f}s")
        con.execute("INSERT INTO _ingest_log VALUES (?,?,?,?,?,?)",
                    (dt.datetime.now().isoformat(timespec="seconds"),
                     f"{start}~{end}", "history", n, f"{len(codes)}codes",
                     f"missing={len(missing or [])}"))
        con.commit()
        n2, mn, mx = con.execute(
            f"SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM {TABLE}").fetchone()
        print(f"[结果] 本次={rows_total} total={n2} 区间={mn}~{mx}")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

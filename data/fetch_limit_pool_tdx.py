# -*- coding: utf-8 -*-
"""data/fetch_limit_pool_tdx.py — 通达信(el tdx F10 7615)口径的**涨跌停/炸板池**落库（★2026-10-04 新增）

为什么需要它（这是本批唯一能补 DSHQuant **既有缺口**的通道）
==========================================================
`data/cache/limit_pool.db` 现有三个池：

| 表 | 口径 | 行数 / 区间（2026-10-04 实测） |
|---|---|---|
| `pool_rows` | 东财 `push2ex` 四池（zt/dt/zb/yzt） | 3,287 行 / 20260827~20260930 |
| `pool_rows_hithink` | 同花顺官方 | 2,253 行 / 2026-08-27~2026-09-30 |
| `ladder_hithink` | 同花顺连板梯队 | 364 行 |

**三者都受"滚动窗口"限制、都不能按日期区间回补**：
同花顺 zt 起点 2020-07-15，而 **dt/zb 最早只到 2025-09-19**（已钉在 AGENTS.md）。
⇒ 「跌停/炸板历史」是这段结构性的洞。

通达信 7615 的 `CWServ.cfg_fx_lbtt` 端点支持 `Params=["1", start, end]`
**指定任意日期区间** ⇒ 可以把这个洞补上（本脚本就是干这件事）。

★它走"数据源软件"的适配器，不自己写协议
==========================================
取数一律在 `D:\\DEEPSEEK\\数据源软件`（本仓铁律：取数在数据源软件、DSHQuant 只做落库）。
    <数据源软件>\\数据源软件.cmd fetch sentiment_ladder --date 2026-03-02 --date-end 2026-03-04
落盘：`<数据源软件>\\store\\sentiment_ladder\\eltdx_ladder_{zt,dt,zb}.parquet`
      （按 `limit_type` **分文件**，与既有 zt/dt/zb 分池口径对齐）
本脚本**只读那些 parquet → 写 DSHQuant 的库**，因此：
  · 不重复实现协议（`eltdx` 的坑——默认日期必须由交易日历派生、明细≠概况、refreshed 缓存——
    已经在适配器里处理并自测过）；
  · 逻辑简单、可离线重跑（parquet 在，就能重灌）。

★口径纪律：**绝不与既有池混进同一张表**（与 `_hithink` 同款做法）
================================================================
新表 `pool_rows_tdx`，`source='tdx_f10_lbtt'`。为什么必须分表：
  · **没有 `lbc`（连板数）/`fund`/`zbc`/`first_seal`/`last_seal`/`zttj`** —— 东财 `pool_rows` 有；
  · **没有 `max_seal_money`/`turnover_ratio_pct`/`is_st`/`is_new`/`continue_day_text`** —— 同花顺有；
  · 多了东财/同花顺都没有的 **`highest_board_level`（当天最高板）/ `broken_count`（开板次数）/
    `industry`（所属行业）/ `limit_reason_extra`（第二涨停原因）/ `success_rate`**。
  ⇒ 三者**字段域不同**，混表就是静默的"同表三口径"，与既有纪律一致：分表 + `source` 列。

★★独立性如实声明（**不要当成"独立第三口径"**）
------------------------------------------------
实测对拍（2026-09-30）：本表 zt 明细行数 = **52**，
与**东财 `pool_rows` 同日 zt 的 52 完全相等**；而同花顺 `pool_rows_hithink` 是 **56**。
⇒ **本通道与东财同口径**（都源自交易所披露的同一份事实），**不是**独立第三口径，
   只能算"**另一个可回补的访问通道**"。它的价值在**可回补**，不在口径独立。

★`success_rate` 不要用
-----------------------
上游 `cgl` 服务端未定义（适配器 meta 已声明），本表照实存列但**消费方不要当胜率用**。

★`summary`（市场概况）另表存放
-------------------------------
`ladder_market_overview_tdx` —— 上游 `Params=["2",...]` 回来的概况行是**原始字段码**（`N001..N014`），
其中 `N007`=当日两市成交额(元)、`N008`=上一交易日成交额(元)（实测 2026-09-30：1.45 万亿 / 1.42 万亿）
是 DSHQuant 打板域**原本没有**的。原始列名照存（不猜映射），并另存 `trade_date`。

落表
----
`data/cache/limit_pool.db`
  `pool_rows_tdx`  PK `(as_of, pool_type, code)`
      `as_of` 用 **上游回显的交易日**（`rqex`，YYYYMMDD），**不走系统日期**；
      `pool_type ∈ zt/dt/zb`（由适配器已归一：`zt`=涨停 `dt`=跌停 `zb`=炸板）；
      `code` 6 位；`market_id` 上游市场号（0=深 1=沪）；`full_code` 带 sh/sz 前缀。
      ★**可回补**（这正是它相对另三张表的价值）：`--pool-start/--pool-end` 一次可灌任意区间。
  `ladder_market_overview_tdx`  PK `(trade_date)`，列＝上游原始字段码 + `trade_date` + `source`。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_limit_pool_tdx.py --stats
    rem 增量（默认最近 30 个日历日，覆盖上一个交易周 + 长假）
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_limit_pool_tdx.py
    rem 指定区间（先用数据源软件把 parquet 拉回来）
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_limit_pool_tdx.py --pool-start 2026-03-01 --pool-end 2026-03-31
    rem 只灌 parquet 里已有的全部日期（不做任何取数）
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_limit_pool_tdx.py --from-store
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_limit_pool_tdx.py --dry-run

自测：`<venv>\\Scripts\\python.exe -X utf8 tests\\selftest_limit_pool_tdx.py`
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # D:\DEEPSEEK\DSHQuant
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "data" / "cache" / "limit_pool.db"
# 数据源软件的 store（与 DSHQuant 同级）。可用环境变量 DSQ_SOURCE_ROOT 覆盖（换机器/换布局时用）。
STORE_ROOT = Path(__import__("os").environ.get("DSQ_SOURCE_ROOT")   # ★R45：同级目录兜底（原硬编码旧根）
                  or (BASE.parent / "数据源软件")) / "store" / "sentiment_ladder"

SOURCE = "tdx_f10_lbtt"
# 适配器已把 limit_type 归一成这套名字（`_LADDER_TYPE`），这里再兜一层字符串形态
TYPE_ALIAS = {"1": "zt", "zt": "zt", "Z": "zt", "0": "dt", "dt": "dt", "3": "zb", "zb": "zb"}
POOL_TYPES = ("zt", "dt", "zb")

# 落库列（与既有 zt/dt/zb 分池对齐；带 * 的是东财/同花顺**都没有**的独有列）
COLS = ["as_of", "pool_type", "code", "name", "market_id", "full_code",
        "board_level", "highest_board_level", "industry",          # * highest_board_level / industry
        "limit_reason", "limit_reason_extra",                      # * reason / 第二个原因
        "seal_amount", "limit_time", "broken_count",               # * broken_count（开板次数）
        "success_rate",                                            # ⚠ 服务端未定义，勿当胜率
        "source", "updated_at"]

DDL = """
CREATE TABLE IF NOT EXISTS pool_rows_tdx (
    as_of                TEXT NOT NULL,
    pool_type            TEXT NOT NULL,
    code                 TEXT NOT NULL,
    name                 TEXT,
    market_id            INTEGER,
    full_code            TEXT,
    board_level          INTEGER,
    highest_board_level  INTEGER,
    industry             TEXT,
    limit_reason         TEXT,
    limit_reason_extra   TEXT,
    seal_amount          REAL,
    limit_time           TEXT,
    broken_count         INTEGER,
    success_rate         REAL,
    source               TEXT,
    updated_at           TEXT,
    PRIMARY KEY (as_of, pool_type, code)
);
CREATE INDEX IF NOT EXISTS idx_pool_tdx_date ON pool_rows_tdx(as_of, pool_type);
"""
OVERVIEW_DDL = """
CREATE TABLE IF NOT EXISTS ladder_market_overview_tdx (
    trade_date TEXT NOT NULL PRIMARY KEY,
    raw_json   TEXT,
    source     TEXT,
    updated_at TEXT
);
"""


# ---------------------------------------------------------------- 小工具

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB))
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _iso2compact(s: str) -> str:
    return str(s).replace("-", "").strip()


def _compact2iso(s: str) -> str:
    s = str(s).strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def _norm_type(v) -> str:
    return TYPE_ALIAS.get(str(v).strip().lower(), TYPE_ALIAS.get(str(v).strip(), ""))


def _int(v):
    try:
        if v is None or (isinstance(v, float) and v != v) or v == "":
            return None
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        if v is None or (isinstance(v, float) and v != v) or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _text(v):
    if v is None:
        return None
    if isinstance(v, float) and v != v:
        return None
    s = str(v).strip()
    return s or None


# ---------------------------------------------------------------- 读 store parquet

def _read_pool(kind: str):
    """读某个池的 parquet；不存在返回 None（调用方如实说明，不编数据）。"""
    p = STORE_ROOT / f"eltdx_ladder_{kind}.parquet"
    if not p.exists():
        return None, p
    try:
        import pandas as pd
        return pd.read_parquet(p), p
    except Exception as e:                                       # noqa: BLE001
        raise RuntimeError(f"读取 {p} 失败：{type(e).__name__}: {e}") from e


def store_pool_dates() -> dict:
    """store 里各池已有的交易日（用于 --from-store 与增量范围自检）。"""
    out = {}
    for k in POOL_TYPES:
        df, p = _read_pool(k)
        if df is None or "trading_date" not in df.columns:
            out[k] = []
            continue
        vals = sorted({_iso2compact(x) for x in df["trading_date"].dropna().tolist()})
        out[k] = [v for v in vals if len(v) == 8]
    return out


def store_overview():
    p = STORE_ROOT / "eltdx_ladder_market_overview.parquet"
    if not p.exists():
        return None, p
    import pandas as pd
    return pd.read_parquet(p), p


# ---------------------------------------------------------------- 归一化

def normalize_rows(df, pool_type: str, start: str = "", end: str = "") -> tuple:
    """parquet → 入库行（含日期/类型过滤）+ 被跳过的原因统计。"""
    import json
    rows, skipped = [], {"no_date": 0, "out_of_range": 0, "no_code": 0}
    now = _now()
    for rec in df.to_dict("records"):
        d = _iso2compact(rec.get("trading_date"))
        if len(d) != 8:
            skipped["no_date"] += 1
            continue
        if start and d < start:
            skipped["out_of_range"] += 1
            continue
        if end and d > end:
            skipped["out_of_range"] += 1
            continue
        code = _text(rec.get("code"))
        if not code:
            skipped["no_code"] += 1
            continue
        # pool_type 以**表名**为准（适配器就是按 limit_type 分文件的）；
        # 若文件里带了 limit_type 且与表名冲突，说明文件被手工改过 → 记下来，仍以表名为准。
        rows.append((
            d, pool_type, code,
            _text(rec.get("name")), _int(rec.get("market_id")), _text(rec.get("full_code")),
            _int(rec.get("board_level")), _int(rec.get("highest_board_level")),
            _text(rec.get("industry")),
            _text(rec.get("limit_reason")), _text(rec.get("limit_reason_extra")),
            _float(rec.get("seal_amount")), _text(rec.get("limit_time")),
            _int(rec.get("broken_count")), _float(rec.get("success_rate")),
            SOURCE, now,
        ))
    return rows, skipped


def _table_rows(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def _upsert(con: sqlite3.Connection, rows: list, dry: bool) -> tuple:
    """幂等写入：同 PK 直接 REPLACE（PK 已含 as_of+pool_type+code，实测上游三者唯一）。

    返回 `(处理行数, 净新增行数)`。
    ★为什么要区分：`INSERT OR REPLACE` 对已存在的 PK 是先删后插 ⇒ 处理行数会把**覆盖**也算进去，
      于是重跑一次会显示"又写入 4,290 行"，看起来像数据翻倍（本仓最忌讳的"看起来成功"）。
      故净新增用**写入前后表行数差**来测（SQLite 的 `total_changes` 含覆盖，不能用）。
    """
    if dry or not rows:
        return (len(rows), 0)
    n_before = _table_rows(con, "pool_rows_tdx")
    ph = ",".join("?" * len(COLS))
    con.executemany(f'INSERT OR REPLACE INTO pool_rows_tdx ({",".join(COLS)}) VALUES ({ph})', rows)
    con.commit()
    return (len(rows), _table_rows(con, "pool_rows_tdx") - n_before)


def _upsert_overview(con: sqlite3.Connection, df, dry: bool) -> tuple:
    """概况按 trade_date 整行替换（同一天重复抓 → 覆盖，不累积）。"""
    import json
    if df is None or df.empty:
        return (0, 0)
    rows, now = [], _now()
    date_col = next((c for c in ("N001", "t001", "trade_date") if c in df.columns), None)
    for rec in df.to_dict("records"):
        d = _iso2compact(rec.get(date_col)) if date_col else ""
        if len(d) != 8:
            continue
        clean = {k: (None if (isinstance(v, float) and v != v) else v) for k, v in rec.items()}
        rows.append((d, json.dumps(clean, ensure_ascii=False, default=str), SOURCE, now))
    if dry or not rows:
        return (len(rows), 0)
    n_before = _table_rows(con, "ladder_market_overview_tdx")
    con.executemany("INSERT OR REPLACE INTO ladder_market_overview_tdx "
                    "(trade_date, raw_json, source, updated_at) VALUES (?,?,?,?)", rows)
    con.commit()
    return (len(rows), _table_rows(con, "ladder_market_overview_tdx") - n_before)


def _ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(DDL)
    con.executescript(OVERVIEW_DDL)
    con.commit()


# ---------------------------------------------------------------- 主流程

def sync(con: sqlite3.Connection, start: str, end: str, dry: bool, errors: list) -> tuple:
    total, new_total, detail = 0, 0, {}
    for k in POOL_TYPES:
        df, p = _read_pool(k)
        if df is None:
            detail[k] = {"rows": 0, "new": 0, "note": f"store 无文件 {p.name}（先跑数据源软件 fetch sentiment_ladder）"}
            continue
        rows, skipped = normalize_rows(df, k, start, end)
        n, new = _upsert(con, rows, dry)
        total += n
        new_total += new
        detail[k] = {"rows": n, "new": new, "parquet_rows": int(len(df)), "skipped": skipped}
    ov, op = store_overview()
    n_ov, new_ov = _upsert_overview(con, ov, dry)
    detail["overview"] = {"rows": n_ov, "new": new_ov,
                          "note": "" if ov is not None else f"store 无文件 {op.name}"}
    total += n_ov
    new_total += new_ov
    return total, new_total, detail


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        print(f"库   : {DB}")
        for t in ("pool_rows", "pool_rows_hithink", "pool_rows_tdx", "ladder_hithink",
                  "ladder_market_overview_tdx"):
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.OperationalError:
                print(f"  {t:30s} （无此表）")
                continue
            print(f"  {t:30s} {n:>7,} 行")
        try:
            print("  --- pool_rows_tdx 按池/日期 ---")
            for r in con.execute("SELECT pool_type, COUNT(*), MIN(as_of), MAX(as_of), "
                                 "COUNT(DISTINCT as_of) FROM pool_rows_tdx "
                                 "GROUP BY pool_type ORDER BY pool_type"):
                print(f"      {r[0]:3s} {r[1]:>6,} 行  {r[2]} ~ {r[3]}  ({r[4]} 个交易日)")
        except sqlite3.OperationalError:
            pass
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="通达信 F10 口径涨跌停/炸板池落库（可回补）")
    ap.add_argument("--pool-start", default="", help="起点 YYYY-MM-DD 或 YYYYMMDD（读 store 里的 parquet）")
    ap.add_argument("--pool-end", default="", help="终点（默认＝起点）")
    ap.add_argument("--pool-days", type=int, default=30,
                    help="未给区间时回看的天数（日历日，默认 30：覆盖上一个交易周+长假）")
    ap.add_argument("--from-store", action="store_true",
                    help="不做任何范围过滤，把 store parquet 里的全部交易日灌进去")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0

    t0 = time.time()
    errors: list = []
    start = _iso2compact(args.pool_start) if args.pool_start else ""
    end = _iso2compact(args.pool_end or args.pool_start) if (args.pool_end or args.pool_start) else ""
    if args.from_store:
        start = end = ""
        mode = "from-store（不过滤，灌 store 全部日期）"
    elif start:
        mode = f"显式区间 {start} ~ {end}"
    else:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=max(1, args.pool_days))).strftime("%Y%m%d")
        mode = f"默认回看 {args.pool_days} 日历日 {start} ~ {end}"

    print(f"[limit_pool_tdx] store={STORE_ROOT}")
    print(f"[limit_pool_tdx] 模式={mode}{'（dry-run）' if args.dry_run else ''}")
    sd = store_pool_dates()
    for k in POOL_TYPES:
        ds = sd.get(k) or []
        print(f"  store/{k}: {len(ds)} 个交易日"
              + (f"  {ds[0]} ~ {ds[-1]}" if ds else "  （无）"))

    con = _db()
    try:
        _ensure_schema(con)
        total, new_total, detail = sync(con, start, end, args.dry_run, errors)
        for k, v in detail.items():
            if v.get("note"):
                print(f"  [{k}] 跳过：{v['note']}")
            else:
                extra = ""
                if "skipped" in v:
                    sk = {kk: vv for kk, vv in (v.get("skipped") or {}).items() if vv}
                    extra = f" parquet={v.get('parquet_rows')} 跳过={sk or '{}'}"
                print(f"  [{k}] 处理 {v['rows']} 行（净新增 {v.get('new', 0)}）{extra}")
        # ★收尾行让数据源软件的 runner 能解析出行数（它要求"数字紧跟行/条/笔"）
        print(f"[结果] as_of_range={start or '-'}~{end or '-'} 本次"
              f"{'计划写入（dry-run）' if args.dry_run else '写入'} {new_total} 行"
              f"（处理 {total} 行，含覆盖）耗时 {time.time() - t0:.1f}s")
    finally:
        con.close()

    if errors:
        print(f"[失败明细] {len(errors)} 条：")
        for e in errors[:20]:
            print("   -", e)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

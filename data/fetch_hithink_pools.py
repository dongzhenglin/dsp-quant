# -*- coding: utf-8 -*-
"""data/fetch_hithink_pools.py — 同花顺口径涨停/跌停/炸板/连板梯队/热榜/飙升榜落库（★2026-10-04 新增）

为什么需要它
------------
本机这些数据**全是单源**：
  · `data/cache/limit_pool.db::pool_rows` 3,287 行 / 20260827~20260930，**只有一个口径**＝
    东财 `push2ex` 四池（写入器 `data/sync_astock_data.py::sync_pools`）。东财 push2 面在本机
    **反复被 IP 级限速**（同风控面的 `push2his` 已被记在案），单源 = 该数据整段断供。
  · `data/cache/hot_rank.db` 的热榜/人气榜来自 **adata**（`hot_rank_ths` 100 / `hot_concept_ths` 40 /
    `lifting` 158 / `pop_rank_east` 0），同为单源。
同花顺官方数据服务（hithink-finance，MIT）在这两块上**独立于东财**（`dq.10jqka.com.cn` 域名），
正好做第二口径与故障回落。本脚本只负责**落库**，取数走 `vendor/hithink-finance` 的 toolkit。

★口径纪律：**绝不与既有单源混进同一张表**
------------------------------------------
新表全部带 `_hithink` 后缀（`pool_rows_hithink` / `ladder_hithink` / `*_hithink_daily`）——
同花顺的涨停池字段（`continue_day_text`/`seal_money`/`limit_up_reason`）、热榜条数（30 条）、
分区键语义都与既有表不同，混表就是静默的「同表两口径」。回落时由调用方在日志/返回值里
写明 `fallback_used=True` 与原因。

★`as_of` 口径（关键，实测有三条不同的时间轴，必须分开处理）
------------------------------------------------------------
1. **涨停/跌停/炸板池 + 热榜/飙升榜（实时）**：上游 item **没有日期字段**，不传 `date_ms` 就按
   「今天」取 → 非交易日必空。故 `as_of` 一律取
   **`data/cache/sector.db::trading_calendar` 的 max(is_trading_day=1)（最近已收盘交易日）**，
   其次才用 hithink `calendar_trading_days()` 的 max(date)；两处都取不到 **直接抛错**
   （禁止用系统日期兜底：2026-10-04 是国庆休市，用系统日期会写进一个不存在的交易日）。
   再由该 `as_of` 换算 `date_ms`（CST 零点毫秒）传给池子端点。
   ★实时榜另存 `snapshot_ts` / `snapshot_date`（上游返回的 `timestamp`），把「数据是哪天抓的」
   与「分区属于哪天」分开 —— 实测 2026-10-04 09:31 的实时榜单内容 ≠ `hot_stock_list_history("2026-09-30")`，
   两者是**不同 vintage**，不可按 as_of 直接 join（详见 doc）。
2. **连板梯队 `special_data_limit_up_ladder()`**：上游自带 30 个交易日的窗口，每个 item 有 `date`
   → `as_of` **直接用上游 item 的 date**（它才是权威），不走日历推导。
3. **热榜历史 `special_data_hot_stock_list_history(date)`**：★实测其**时间轴是「日历日」不是「交易日」**
   —— 2025-10-30 / 10-31 / 11-01(周六) / 11-02(周日) / 11-03 五个日期返回**五份不同榜单**
   （top1 分别是 000592 / 000592 / 000981 / 000592 / 603686）。
   ⇒ 若强按「最近已收盘交易日」当 as_of，`hot_rank_hithink_history` 的 PK `(as_of, thscode)`
   会让 10-01~10-08 全部撞到同一个 as_of=2026-09-30 并**互相覆盖**（静默丢行）。
   故本表的 `as_of` = **上游回显的 date**（自行成轴），并另存 `rank_date` 供对账；
   这是对「as_of 必须由交易日历派生」的**唯一豁免**，理由＝强行套用会丢数据。
   可回补窗口：上游限「一年内」（2020-01-02 报 `code=1003 date must be within one year`）。

分页（★不要只取第一页）
------------------------
池子端点 `size ∈ [1,200]`，返回 `pagination{total,pages,size,page}`。
实测 2026-09-30 zt `total=56`（size=50 时会漏 6 行）、2026-06-30 zt `total=166`（size=50 漏 116 行）。
本脚本按 `size=100` 翻到 `page >= pages` 为止，并**校验累计行数 == pagination.total**，不符即报错。

落表
----
`data/cache/limit_pool.db`
  `pool_rows_hithink`  PK `(as_of, pool_type, thscode)`，`pool_type ∈ zt/dt/zb`
      字段并集（哪张池子没有的字段留 NULL）：
        `ticker,name,is_st,is_new,last_price,price_change_ratio_pct,limit_up_time,
         limit_up_reason,continue_day_text,continue_day_cnt,seal_money,max_seal_money,
         first_limit_time,last_limit_time,turnover_ratio_pct,turnover,open_times`
      口径：`seal_money`/`max_seal_money` 单位＝元；`*_ratio_pct` 单位＝%；时间字段 `HH:MM` 文本。
  `ladder_hithink`      PK `(as_of, board_num, thscode)`
      `board_level ∈ two_board..seven_over`，`board_num` 2..7（7=七板及以上）；
      `seal_nextday`(次日是否封板，0/1/NULL) / `sign_level` 上游原值；`board_cap` ＝该层级上游窗口上限。
      ★**该表是「截断样本」**：上游 `window.board_caps` 实测 two_board=4 … seven_over=1，
      每层最多给这么多只 ⇒ 只可用于「最高板/梯队形状」，**不可当某层总数**。
`data/cache/hot_rank.db`
  `hot_rank_hithink_daily`     PK `(as_of, period, thscode)`，`period ∈ day/hour`（上游只支持这两个）
      实时热股榜。**30 行/次**（不是 100；★与既有 `hot_rank_ths` 的 100 行不同口径，勿混）。
  `skyrocket_hithink_daily`    同一形状，实时飙升榜（同为 30 行）。
  `hot_rank_hithink_history`   PK `(as_of, thscode)`，来自 `hot_stock_list_history(date)`（30 行/日）。
每张表都有 `source='hithink_finance'` 与 `fetched_at`。

凭据 / 代理：与 `data/fetcher_hithink.py` 同源；调用前 pop 掉 6 个代理环境变量；Key 不落盘。

配置（`config/params.yaml::data.hithink_finance`，缺失不崩溃）：
  `enabled`(True) / `limit_pool_db`("data/cache/limit_pool.db") / `hot_db`("data/cache/hot_rank.db") /
  `pool_page_size`(100) / `hot_periods`(["day","hour"]) / `hot_history_days`(30)

用法
----
    python -X utf8 data/fetch_hithink_pools.py                       # 池子 + 梯队 + 实时榜
    python -X utf8 data/fetch_hithink_pools.py --only history --history-days 30
    python -X utf8 data/fetch_hithink_pools.py --only pools --as-of 2026-06-30   # 指定日回补
    python -X utf8 data/fetch_hithink_pools.py --stats
    python -X utf8 data/fetch_hithink_pools.py --dry-run

退出码：0 成功；2 有部分取数失败（失败明细打在 stdout，已落行仍有效）；1 前置条件不满足。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ★国内源直连：必须在 import/调用上游 toolkit 之前清掉代理
for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

VENDOR = BASE / "vendor" / "hithink-finance"
TOOLKIT = VENDOR / "python" / "toolkit" / "fuyao" / "scripts"
CST = timezone(timedelta(hours=8))
SOURCE = "hithink_finance"
POOL_TYPES = ("zt", "dt", "zb")
BOARD_LEVELS = ("two_board", "three_board", "four_board", "five_board", "six_board", "seven_over")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_CONFIG = {
    "enabled": True,
    "limit_pool_db": "data/cache/limit_pool.db",
    "hot_db": "data/cache/hot_rank.db",
    "pool_page_size": 100,
    "hot_periods": ["day", "hour"],
    "hot_history_days": 30,
}


def cfg() -> dict:
    c = dict(DEFAULT_CONFIG)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            blob = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            sec = (blob.get("data") or {}).get("hithink_finance") or {}
            for k, v in sec.items():
                if k in c and v is not None:
                    c[k] = v
    except Exception:
        pass
    return c


def client():
    if not TOOLKIT.is_dir():
        raise RuntimeError(f"未找到 hithink-finance toolkit：{TOOLKIT}")
    path = str(TOOLKIT)
    if path not in sys.path:
        sys.path.insert(0, path)
    import fuyao_client                                          # noqa: PLC0415
    return fuyao_client


def has_api_key() -> bool:
    """上游统一 Key 是否可用（环境变量 → credentials.env → 旧变量，与 fuyao_client 同口径）。

    ★2026-11-21：本机 `%APPDATA%\\hithink-finance\\credentials.env` 已不存在（实测 09-30 后
      同花顺池再无新数据），而本脚本过去**直接抛 RuntimeError** ⇒ 数据页把整个 `sentiment`
      域判成红色「更新失败」——可该域真正的主数据来自开盘啦/财联社（2/3 写入器当天成功）。
      「缺凭据」是**上游受限**，不是脚本坏了：改为如实说明并 `跳过（非失败）`，
      由 runner 记 no-op（页面中性），不再污染域状态。
    """
    try:
        from marketdb.credentials import resolve_api_key        # noqa: PLC0415
        return bool(resolve_api_key())
    except Exception:                                            # noqa: BLE001
        # marketdb 不可用时退回环境变量判据（宁可多跑一次真请求，也不谎报"缺 Key"）
        import os
        return bool(os.environ.get("HITHINK_FINANCE_API_KEY")
                    or os.environ.get("FUYAO_TOKEN") or os.environ.get("API_KEY"))


def _resolve(p: str) -> Path:
    q = Path(str(p))
    return q if q.is_absolute() else BASE / q


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ms(d: str) -> int:
    """`YYYY-MM-DD` → CST 零点毫秒（上游 date_ms 口径；实测 2026-09-30 → 1790697600000）。"""
    return int(datetime.strptime(str(d)[:10], "%Y-%m-%d").replace(tzinfo=CST).timestamp() * 1000)


# ─────────────────────────── DDL ───────────────────────────
_POOL_DDL = """
-- 同花顺口径涨停/跌停/炸板池（第二口径；★与东财 pool_rows 分表，勿混）
-- as_of = 最近已收盘交易日 YYYY-MM-DD（由 sector.db::trading_calendar 派生，禁用系统日期）
-- pool_type: zt=涨停 dt=跌停 zb=炸板
-- seal_money/max_seal_money 单位＝元；*_ratio_pct 单位＝%；时间为 HH:MM 文本
CREATE TABLE IF NOT EXISTS pool_rows_hithink (
    as_of TEXT NOT NULL, pool_type TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT,
    is_st INTEGER, is_new INTEGER, last_price REAL, price_change_ratio_pct REAL,
    limit_up_time TEXT, limit_up_reason TEXT, continue_day_text TEXT, continue_day_cnt INTEGER,
    seal_money REAL, max_seal_money REAL, first_limit_time TEXT, last_limit_time TEXT,
    turnover_ratio_pct REAL, turnover REAL, open_times INTEGER,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, pool_type, thscode));
CREATE INDEX IF NOT EXISTS idx_pool_hithink_date ON pool_rows_hithink(as_of, pool_type);

-- 连板天梯（★截断样本：上游每层最多给 board_cap 只，见 notes）
-- board_level: two_board..seven_over；board_num 2..7（7=七板及以上）
CREATE TABLE IF NOT EXISTS ladder_hithink (
    as_of TEXT NOT NULL, board_num INTEGER NOT NULL, thscode TEXT NOT NULL,
    board_level TEXT, ticker TEXT, name TEXT, seal_nextday INTEGER, sign_level INTEGER,
    board_cap INTEGER, source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, board_num, thscode));
"""
_HOT_DDL = """
-- 同花顺实时热股榜（period day/hour，上游只支持这两个；每次 30 行）
-- as_of = 最近已收盘交易日（日历派生）；snapshot_ts/snapshot_date = 上游实时时间戳（数据实际抓取时刻）
CREATE TABLE IF NOT EXISTS hot_rank_hithink_daily (
    as_of TEXT NOT NULL, period TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT,
    rank INTEGER, heat REAL, rank_change INTEGER, rank_trend TEXT,
    snapshot_ts TEXT, snapshot_date TEXT, source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, period, thscode));
-- 同花顺实时飙升榜（同形状）
CREATE TABLE IF NOT EXISTS skyrocket_hithink_daily (
    as_of TEXT NOT NULL, period TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT,
    rank INTEGER, heat REAL, rank_change INTEGER, rank_trend TEXT,
    snapshot_ts TEXT, snapshot_date TEXT, source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, period, thscode));
-- 热榜历史（★上游时间轴＝日历日；as_of = 上游回显 date，非交易日历派生 —— 见脚本头 ★3）
CREATE TABLE IF NOT EXISTS hot_rank_hithink_history (
    as_of TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT, rank INTEGER,
    rank_date TEXT, date_ms INTEGER, source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, thscode));
"""

POOL_COLS = ["as_of", "pool_type", "thscode", "ticker", "name", "is_st", "is_new",
             "last_price", "price_change_ratio_pct", "limit_up_time", "limit_up_reason",
             "continue_day_text", "continue_day_cnt", "seal_money", "max_seal_money",
             "first_limit_time", "last_limit_time", "turnover_ratio_pct", "turnover",
             "open_times", "source", "fetched_at"]
LADDER_COLS = ["as_of", "board_num", "thscode", "board_level", "ticker", "name",
               "seal_nextday", "sign_level", "board_cap", "source", "fetched_at"]
HOT_COLS = ["as_of", "period", "thscode", "ticker", "name", "rank", "heat", "rank_change",
            "rank_trend", "snapshot_ts", "snapshot_date", "source", "fetched_at"]
HIST_COLS = ["as_of", "thscode", "ticker", "name", "rank", "rank_date", "date_ms",
             "source", "fetched_at"]


def _db(path_key: str) -> sqlite3.Connection:
    p = _resolve(cfg()[path_key])
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    con.executescript(_POOL_DDL if path_key == "limit_pool_db" else _HOT_DDL)
    con.commit()
    return con


def _write(con: sqlite3.Connection, table: str, cols: list, rows: list,
           where: str, params: tuple) -> tuple:
    """先按 scope 删旧行 → 再插；返回 (写入行, 删掉旧行)。空 rows 不调用（绝不清空好数据）。"""
    old = con.execute("SELECT COUNT(*) FROM %s WHERE %s" % (table, where), params).fetchone()[0]
    con.execute("DELETE FROM %s WHERE %s" % (table, where), params)
    if rows:
        con.executemany("INSERT OR REPLACE INTO %s (%s) VALUES (%s)"
                        % (table, ",".join(cols), ",".join("?" * len(cols))), rows)
    con.commit()
    return len(rows), old


# ─────────────────────────── 交易日历 ───────────────────────────
def _cal_today() -> str:
    """今天的紧凑 `'YYYYMMDD'`（**Asia/Shanghai**）——交易日查询的**日期上界**。

    ★2026-10-04 第十六批（E2）新增：`trading_calendar` 的"取最近交易日"查询过去都没有上界，
      完全依赖"表里没有未来行"。一旦官方**排定表**（含未来日期）写进同一张表，
      `MAX(date)` 会返回未来日（Lead 受控复现：20261231）。上界必须显式写进 SQL。
      口径与 `data/trade_calendar.py::today_cst()` 一致（显式上海时区，不用系统 UTC 日）。
    """
    import datetime as _dtc
    try:
        from zoneinfo import ZoneInfo
        return _dtc.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    except Exception:                                          # noqa: BLE001
        return (_dtc.datetime.utcnow() + _dtc.timedelta(hours=8)).strftime("%Y%m%d")


def latest_closed_trading_day() -> tuple:
    """(YYYY-MM-DD, 依据)。优先 sector.db::trading_calendar，其次 hithink 日历；都失败即抛错。"""
    cal = BASE / "data" / "cache" / "sector.db"
    if cal.exists():
        try:
            con = sqlite3.connect("file:%s?mode=ro" % cal.as_posix(), uri=True, timeout=30)
            try:
                # ★2026-10-04 第十六批（E2）：加**日期上界**。原为无界限的
                #   `SELECT MAX(date) ... WHERE is_trading_day=1` ⇒ 一旦官方**排定表**（含未来日期）
                #   落库到同一张表，MAX(date) 会返回**未来日**（Lead 受控复现：20261231）。
                #   上界 = Asia/Shanghai 的今天（口径见 data/trade_calendar.py::today_cst()）。
                _up = _cal_today()
                row = con.execute("SELECT MAX(date) FROM trading_calendar "
                                  "WHERE is_trading_day=1 AND date<=?", (_up,)).fetchone()
            finally:
                con.close()
            if row and row[0]:
                s = str(row[0])[:8]
                return "%s-%s-%s" % (s[:4], s[4:6], s[6:8]), "sector.db::trading_calendar"
        except Exception:
            pass
    days = client().calendar_trading_days()
    if not days:
        raise RuntimeError("交易日历两处都取不到 → 拒绝用系统日期兜底（休市日会写错分区）")
    s = str(max(d["date"] for d in days))[:8]
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:8]), "hithink:calendar_trading_days"


# ─────────────────────────── 1) 涨跌停/炸板池 ───────────────────────────
_POOL_FN = {"zt": "special_data_limit_up_pool", "dt": "special_data_limit_down_pool",
            "zb": "special_data_limit_break_pool"}


def fetch_pool(fc, pool_type: str, as_of: str, size: int = 100) -> list:
    """按 `pagination.pages` 翻全；累计行数与 `pagination.total` 不符即抛错（不静默截断）。"""
    fn = getattr(fc, _POOL_FN[pool_type])
    ms = _ms(as_of)
    out, page = [], 1
    while True:
        r = fn(date_ms=ms, page=page, size=size)
        items = (r or {}).get("item") or []
        out.extend(items)
        pg = (r or {}).get("pagination") or {}
        pages = int(pg.get("pages") or 1)
        if page >= pages:
            total = pg.get("total")
            if total is not None and int(total) != len(out):
                raise RuntimeError("pool %s %s 分页不一致：累计 %d ≠ total %s（page=%d/%d）"
                                   % (pool_type, as_of, len(out), total, page, pages))
            break
        page += 1
        if page > 50:
            raise RuntimeError("pool %s %s 翻页超过 50 页，疑似上游异常" % (pool_type, as_of))
    return out


def sync_pools(fc, con, as_of: str, errors: list, dry: bool, size: int = 100,
               zeros: list | None = None) -> int:
    """落 `(as_of, zt/dt/zb)` 三个池子。`con` 由调用方给（可复用既有连接，见
    `data/sync_astock_data.py` 的东财→同花顺回落接线）。"""
    con.executescript(_POOL_DDL)          # CREATE TABLE IF NOT EXISTS，幂等；保证调用方连接已建表
    now = _now()
    zeros = zeros if zeros is not None else []
    n_all = 0
    for pt in POOL_TYPES:
        try:
            items = fetch_pool(fc, pt, as_of, size)
        except Exception as e:                                    # noqa: BLE001
            errors.append("pool %s %s: %s %s" % (pt, as_of, type(e).__name__, str(e)[:140]))
            print("  [失败] pool %s %s: %s %s" % (pt, as_of, type(e).__name__, str(e)[:140]))
            continue
        if not items:
            # ★区分「真故障」与「合法的零」：
            #   zt（涨停）在交易日 0 行不可信（全市场不可能一只涨停都没有）→ 按失败记账。
            #   dt/zb 0 行是**合法值**：实测 2026-09-01 / 2026-09-08 东财 pool_rows 同样没有 dt 行
            #   （两源独立印证「那两天确实没有跌停股」）→ 记为零值，不写行、不算故障。
            if pt in ("dt", "zb"):
                zeros.append("pool %s %s" % (pt, as_of))
                print("  [零值] pool %s %s: 上游 0 行（与东财 pool_rows 同日一致 ⇒ 该日确实无此池）"
                      % (pt, as_of))
                continue
            errors.append("pool %s %s: 0 行" % (pt, as_of))
            print("  [失败] pool %s %s: 上游 0 行（交易日涨停池为 0 不可信 → 如实失败，不写空表）"
                  % (pt, as_of))
            continue
        rows = []
        _n_nocode = 0
        for i in items:
            _c = _code_of(i)
            if not _c:
                _n_nocode += 1
                continue
            rows.append((as_of, pt, _c, i.get("ticker"), i.get("name"),
                         _int(i.get("is_st")), _int(i.get("is_new")), i.get("last_price"),
                         i.get("price_change_ratio_pct"), i.get("limit_up_time"),
                         i.get("limit_up_reason"), i.get("continue_day_text"),
                         i.get("continue_day_cnt"), i.get("seal_money"), i.get("max_seal_money"),
                         i.get("first_limit_time"), i.get("last_limit_time"),
                         i.get("turnover_ratio_pct"), i.get("turnover"), i.get("open_times"),
                         SOURCE, now))
        if _n_nocode:
            print("  [跳过] pool_rows_hithink %s %s：%d 行既无 thscode 也无 ticker（上游脏行）"
                  % (as_of, pt, _n_nocode))
        if dry:
            print("  [dry-run] pool_rows_hithink %s %s → %d 行" % (as_of, pt, len(rows)))
            continue
        n, old = _write(con, "pool_rows_hithink", POOL_COLS, rows,
                        "as_of=? AND pool_type=?", (as_of, pt))
        n_all += n
        print("  [入库] pool_rows_hithink %s %s → %d 行（替换旧 %d 行）" % (as_of, pt, n, old))
    return n_all


def _code_of(item: dict) -> str | None:
    """`thscode` → 带后缀的 6 位代码；缺失时用 `ticker` 经 code_norm 补后缀；都没有返回 None。

    ★为什么必须兜底（2026-11-28 R707 实测）：10-08~11-19 的回补里，有 4 天各 1 行 `thscode` 为 null
      而 `ticker` 有值（如 2026-10-09 zt、2026-10-26/27 dt、2026-11-04 zt）⇒ 直接 INSERT 撞
      `NOT NULL constraint failed: pool_rows_hithink.thscode`，**整日回补中断**。
    """
    v = item.get("thscode")
    if v and str(v).strip():
        return str(v).strip()
    tk = item.get("ticker") or item.get("code") or item.get("stock_code")
    if not tk or not str(tk).strip():
        return None
    try:
        from data.code_norm import to_suffix
        return to_suffix(str(tk).strip())
    except Exception:                                          # noqa: BLE001
        s = str(tk).strip()
        if "." in s:
            return s
        return s + (".SH" if s[:1] in ("6", "5", "9") else (".BJ" if s[:1] in ("4", "8") else ".SZ"))


def _int(v):
    if v is None:
        return None
    try:
        return int(bool(v)) if isinstance(v, bool) else int(v)
    except (TypeError, ValueError):
        return None


# ─────────────────────────── 2) 连板梯队 ───────────────────────────
def sync_ladder(fc, con, errors: list, dry: bool) -> int:
    now = _now()
    r = fc.special_data_limit_up_ladder()
    items = (r or {}).get("item") or []
    if not items:
        errors.append("ladder: 上游 0 行")
        print("  [失败] ladder: 上游 0 行")
        return 0
    caps = ((r or {}).get("window") or {}).get("board_caps") or {}
    rows, days = [], []
    for day in items:
        d = day.get("date")
        if not d:
            continue
        days.append(d)
        boards = day.get("boards") or {}
        for lvl in BOARD_LEVELS:
            for b in (boards.get(lvl) or []):
                bn = b.get("board_num")
                if bn is None:
                    bn = BOARD_LEVELS.index(lvl) + 2
                rows.append((d, int(bn), b.get("thscode"), lvl, b.get("ticker"), b.get("name"),
                             _int(b.get("seal_nextday")), b.get("sign_level"), caps.get(lvl),
                             SOURCE, now))
    if not rows:
        errors.append("ladder: 解析出 0 行")
        print("  [失败] ladder: 解析出 0 行")
        return 0
    if dry:
        print("  [dry-run] ladder_hithink %s~%s → %d 行" % (min(days), max(days), len(rows)))
        return 0
    lo, hi = min(days), max(days)
    n, old = _write(con, "ladder_hithink", LADDER_COLS, rows,
                    "as_of>=? AND as_of<=?", (lo, hi))
    print("  [入库] ladder_hithink %s~%s（%d 个交易日）→ %d 行（替换旧 %d 行）  "
          "★每层上限 board_caps=%s ⇒ 截断样本" % (lo, hi, len(set(days)), n, old, caps))
    return n


# ─────────────────────────── 3) 实时热榜 / 飙升榜 ───────────────────────────
def _live_rows(fc, fn_name: str, period: str, as_of: str, now: str) -> tuple:
    r = getattr(fc, fn_name)(period)
    items = (r or {}).get("item") or []
    ts = (r or {}).get("timestamp")
    ts_iso = ts_date = None
    if ts:
        dt = datetime.fromtimestamp(int(ts) / 1000, CST)
        ts_iso, ts_date = dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")
    rows = []
    for i in items:
        try:
            heat = float(i.get("heat")) if i.get("heat") is not None else None
        except (TypeError, ValueError):
            heat = None
        rows.append((as_of, period, i.get("thscode"), i.get("ticker"), i.get("name"),
                     i.get("rank"), heat, i.get("rank_change"), i.get("rank_trend"),
                     ts_iso, ts_date, SOURCE, now))
    return rows, ts_iso


def write_live_lists(as_of: str = "", dry_run: bool = False, periods: list | None = None) -> dict:
    """实时热股榜 + 飙升榜 → `hot_rank.db`。**供 fallback 复用**（见 data/fetch_hot_rank.py）。

    返回 `{"as_of","hot","skyrocket","periods","errors","source","fallback_used"}`；
    失败明细在 `errors`，调用方必须如实上报（本函数不吞异常，只把异常转成 errors 条目并计数）。
    """
    cfgd = cfg()
    as_of = as_of or latest_closed_trading_day()[0]
    periods = periods or list(cfgd["hot_periods"])
    fc = client()
    con = _db("hot_db")
    errors, res = [], {}
    try:
        now = _now()
        for table, fn_name, key in (("hot_rank_hithink_daily", "special_data_hot_stock_list", "hot"),
                                    ("skyrocket_hithink_daily", "special_data_skyrocket_list",
                                     "skyrocket")):
            n_tot, keys = 0, []
            for period in periods:
                try:
                    rows, ts_iso = _live_rows(fc, fn_name, period, as_of, now)
                except Exception as e:                            # noqa: BLE001
                    errors.append("%s(%s): %s %s" % (fn_name, period, type(e).__name__, str(e)[:120]))
                    print("  [失败] %s(%s): %s %s" % (fn_name, period, type(e).__name__, str(e)[:120]))
                    continue
                if not rows:
                    errors.append("%s(%s): 0 行" % (fn_name, period))
                    print("  [失败] %s(%s): 上游 0 行" % (fn_name, period))
                    continue
                if dry_run:
                    print("  [dry-run] %s %s(%s) → %d 行" % (table, as_of, period, len(rows)))
                    n_tot += len(rows)
                    continue
                n, old = _write(con, table, HOT_COLS, rows, "as_of=? AND period=?", (as_of, period))
                n_tot += n
                keys.append("%s:%d" % (period, n))
                print("  [入库] %s as_of=%s period=%s → %d 行（快照时间 %s，替换旧 %d 行）"
                      % (table, as_of, period, n, ts_iso, old))
            res[key] = n_tot
            res[key + "_detail"] = keys
    finally:
        con.close()
    res.update({"as_of": as_of, "periods": periods, "errors": errors,
                "source": SOURCE, "fallback_used": True})
    return res


# ─────────────────────────── 4) 热榜历史 ───────────────────────────
def sync_hot_history(fc, con, dates: list, errors: list, dry: bool) -> int:
    now = _now()
    n_all = 0
    for d in dates:
        try:
            r = fc.special_data_hot_stock_list_history(d)
        except Exception as e:                                    # noqa: BLE001
            errors.append("history %s: %s %s" % (d, type(e).__name__, str(e)[:120]))
            print("  [失败] history %s: %s %s" % (d, type(e).__name__, str(e)[:120]))
            continue
        items = (r or {}).get("item") or []
        if not items:
            errors.append("history %s: 0 行" % d)
            print("  [失败] history %s: 上游 0 行" % d)
            continue
        as_of = str(r.get("date") or d)          # ★as_of = 上游回显 date（日历日轴，见脚本头 ★3）
        rows = [(as_of, i.get("thscode"), i.get("ticker"), i.get("name"), i.get("rank"),
                 as_of, r.get("date_ms"), SOURCE, now) for i in items]
        if dry:
            print("  [dry-run] hot_rank_hithink_history %s → %d 行" % (as_of, len(rows)))
            continue
        n, old = _write(con, "hot_rank_hithink_history", HIST_COLS, rows, "as_of=?", (as_of,))
        n_all += n
        print("  [入库] hot_rank_hithink_history %s → %d 行（替换旧 %d 行）" % (as_of, n, old))
    return n_all


def pool_dates(days: int, start: str = "", end: str = "") -> list:
    """涨停/跌停/炸板的回补日期列表 —— ★只枚举**交易日**（来自 sector.db::trading_calendar）。

    为什么不能按日历日枚举：池子端点对非交易日**返回 0 行**（实测 2026-10-01/10-02 全 0），
    按日历日枚举会把 8 个休市日全变成「失败」。读不到日历即抛错（不猜）。
    """
    cal = BASE / "data" / "cache" / "sector.db"
    if not cal.exists():
        raise RuntimeError("sector.db 不可用 → 无法枚举交易日")
    hi = (end or latest_closed_trading_day()[0]).replace("-", "")
    con = sqlite3.connect("file:%s?mode=ro" % cal.as_posix(), uri=True, timeout=30)
    try:
        if start:
            rows = [r[0] for r in con.execute(
                "SELECT date FROM trading_calendar WHERE is_trading_day=1 AND date>=? AND date<=? "
                "ORDER BY date", (start.replace("-", ""), hi))]
        else:
            rows = [r[0] for r in con.execute(
                "SELECT date FROM trading_calendar WHERE is_trading_day=1 AND date<=? "
                "ORDER BY date DESC LIMIT ?", (hi, int(days)))]
            rows = sorted(rows)
    finally:
        con.close()
    if not rows:
        raise RuntimeError("交易日历在 %s 之前没有交易日" % hi)
    return ["%s-%s-%s" % (s[:4], s[4:6], s[6:8]) for s in rows]


def history_dates(days: int, start: str = "", end: str = "") -> list:
    """回补日期列表。

    ★上游热榜历史的时间轴是**日历日**（实测周六/周日也有独立榜单）⇒ 这里按**日历日**枚举。
    锚点不取系统日期：默认终点 = hithink `calendar_trading_days()` 的 max(date)（API 事实，
    而非本机挂钟），再往前推 `days` 个日历日。要补挂钟日之后的日历日（如 2026-10-01~10-04），
    用 `--history-start/--history-end` 显式给出。
    """
    if start or end:
        if not (start and end):
            raise ValueError("--history-start 与 --history-end 必须同时给出")
        d0 = datetime.strptime(start[:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(end[:10], "%Y-%m-%d").date()
    else:
        anchor, basis = latest_closed_trading_day()
        d1 = datetime.strptime(anchor, "%Y-%m-%d").date()
        d0 = d1 - timedelta(days=int(days) - 1)
    if d0 > d1:
        raise ValueError("history 区间起点晚于终点：%s > %s" % (d0, d1))
    out, cur = [], d0
    while cur <= d1:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


# ─────────────────────────── stats ───────────────────────────
def stats() -> None:
    print("[统计] 实测时间 %s" % _now())
    specs = [("limit_pool_db", "pool_rows_hithink", "as_of", "thscode"),
             ("limit_pool_db", "ladder_hithink", "as_of", "thscode"),
             ("hot_db", "hot_rank_hithink_daily", "as_of", "thscode"),
             ("hot_db", "skyrocket_hithink_daily", "as_of", "thscode"),
             ("hot_db", "hot_rank_hithink_history", "as_of", "thscode")]
    for key, table, d, k in specs:
        p = _resolve(cfg()[key])
        if not p.exists():
            print("  %s: 文件不存在 %s" % (table, p))
            continue
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=30)
        try:
            n, mn, mx, keys = con.execute(
                "SELECT COUNT(*), MIN(%s), MAX(%s), COUNT(DISTINCT %s) FROM %s"
                % (d, d, k, table)).fetchone()
            extra = ""
            if table == "pool_rows_hithink":
                extra = "  " + str(con.execute(
                    "SELECT pool_type, COUNT(*) FROM pool_rows_hithink GROUP BY pool_type").fetchall())
            if table.endswith("_daily"):
                extra = "  " + str(con.execute(
                    "SELECT period, COUNT(*) FROM %s GROUP BY period" % table).fetchall())
            print("  %s: 行=%d  %s=%s~%s  去重 %s=%d%s" % (table, n, d, mn, mx, k, keys, extra))
        except sqlite3.OperationalError as e:
            print("  %s: 表不存在/结构不符（%s）" % (table, str(e)[:60]))
        finally:
            con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="hithink 涨跌停/炸板/梯队/热榜 → limit_pool.db + hot_rank.db")
    ap.add_argument("--only", default="pools,ladder,hot,history",
                    help="逗号分隔：pools,ladder,hot,history")
    ap.add_argument("--as-of", default="", help="显式覆盖 as_of（pools/hot；默认日历派生）")
    ap.add_argument("--pool-days", type=int, default=1, help="池子回补最近 N 个交易日（默认 1＝只 as_of）")
    ap.add_argument("--pool-start", default="", help="池子回补起点 YYYY-MM-DD（与 --pool-end 配对）")
    ap.add_argument("--pool-end", default="", help="池子回补终点 YYYY-MM-DD（默认＝as_of）")
    ap.add_argument("--history-days", type=int, default=0, help="热榜历史回补天数（默认读配置 30）")
    ap.add_argument("--history-start", default="")
    ap.add_argument("--history-end", default="")
    ap.add_argument("--periods", default="", help="热榜周期，逗号分隔（默认 day,hour）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0
    if not cfg()["enabled"]:
        print("[退出] config/params.yaml::data.hithink_finance.enabled=False")
        return 0
    if not has_api_key():
        print("[缺少凭据] 未配置 HITHINK_FINANCE_API_KEY（或 %APPDATA%\\hithink-finance\\credentials.env）")
        print("           申请入口 https://fuyao.aicubes.cn/admin/ ；本域仍有开盘啦/财联社备用源")
        print("[跳过源] 同花顺涨跌停池/热榜本次不适用（缺凭据）→ 交给链路下一源")
        return 0

    want = {s.strip() for s in args.only.split(",") if s.strip()}
    errors = []                                                   # type: list
    zeros = []                                                    # type: list
    t0 = time.time()
    total = 0

    if args.as_of:
        as_of = str(args.as_of)[:10]
        print("[警告] --as-of 显式覆盖 = %s（非日历派生，请自证是交易日）" % as_of)
    else:
        as_of, basis = latest_closed_trading_day()
        print("[as_of] 最近已收盘交易日 = %s（依据 %s；**不用系统日期**）" % (as_of, basis))
    print("[date_ms] %s → %d（CST 零点毫秒，池子端点必须带，否则按『今天』取→非交易日必空）"
          % (as_of, _ms(as_of)))

    fc = client()
    if "pools" in want or "ladder" in want:
        dates = pool_dates(args.pool_days, args.pool_start, args.pool_end) \
            if ("pools" in want and (args.pool_days > 1 or args.pool_start)) else [as_of]
        if dates != [as_of]:
            print("[pools] 回补 %d 个交易日：%s ~ %s（★只枚举交易日；非交易日上游返回 0 行）"
                  % (len(dates), dates[0], dates[-1]))
        con = _db("limit_pool_db")
        try:
            if "pools" in want:
                for d in dates:
                    total += sync_pools(fc, con, d, errors, args.dry_run,
                                        int(cfg()["pool_page_size"]), zeros)
            if "ladder" in want:
                total += sync_ladder(fc, con, errors, args.dry_run)
        finally:
            con.close()

    if "hot" in want:
        periods = [s.strip() for s in args.periods.split(",") if s.strip()] or list(cfg()["hot_periods"])
        r = write_live_lists(as_of, args.dry_run, periods)
        errors.extend(r["errors"])
        total += r["hot"] + r["skyrocket"]

    if "history" in want:
        days = args.history_days or int(cfg()["hot_history_days"])
        dates = history_dates(days, args.history_start, args.history_end)
        print("[history] 回补 %d 个日历日：%s ~ %s（★上游时间轴=日历日，非交易日历）"
              % (len(dates), dates[0], dates[-1]))
        con = _db("hot_db")
        try:
            total += sync_hot_history(fc, con, dates, errors, args.dry_run)
        finally:
            con.close()

    print("[结果] as_of=%s 本次%s %d 行 耗时 %.1fs"
          % (as_of, "计划写入（dry-run）" if args.dry_run else "写入", total, time.time() - t0))
    stats()
    if zeros:
        print("[零值-非故障] %d 条（该交易日上游确实无此池，已与东财同日对拍）：%s"
              % (len(zeros), ",".join(zeros[:20])))
    if errors:
        print("[失败明细] %d 条：" % len(errors))
        for e in errors[:40]:
            print("   -", e)
        return 2
    return 0


if __name__ == "__main__":
    # ★2026-11-26（R649）：顶层异常兜底 —— 目的不是"吞异常"，而是**把完整堆栈打全**。
    #   起因：2026-11-25 22:45 数据源软件报「退出码 1; stderr=...」只截到一行，堆栈被截断，
    #   事后无法定位（R643 查过四处 _write 与五张表结构，均无静态缺陷，无法复现）。
    #   行为：异常 ⇒ 完整 traceback 打到 stderr，并追加到 logs/fetch_hithink_pools_error.log，
    #        以**退出码 3** 结束（仍是失败，不掩盖问题）。
    import traceback as _tb
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        _text = _tb.format_exc()
        sys.stderr.write(_text)
        try:
            _p = Path(__file__).resolve().parent.parent / "logs" / "fetch_hithink_pools_error.log"
            with _p.open("a", encoding="utf-8") as _f:
                _f.write("\n=== %s ===\n%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), _text))
        except Exception:
            pass
        raise SystemExit(3)

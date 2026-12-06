# -*- coding: utf-8 -*-
"""data/fetch_hithink_futures.py — 期货基差 / 仓单 / 品种持仓排名落库（★2026-10-04 新增）

为什么需要它
------------
`data/cache/futures.db` 此前**只有 3 张表**（`futures_bars` 111,755 / `option_bars` 3,224,432 /
`_ingest_log` 191，来源＝五家交易所官网日行情文件，写入器 `data/fetch_futures_official.py`）。
交易所官网**只给行情**，不给「基差」「仓单」「品种多空持仓」这三类衍生面 —— 全库空白。
同花顺官方数据服务（hithink-finance，MIT，`vendor/hithink-finance/`）恰好提供这三类，
且 `docs/hithink-finance接入说明.md` 记录的 32 项能力体检里它们已全绿。

★与「交易所官网可回补」的差别（重要）
--------------------------------------
本文件的三个端点**都能回补历史**（实测：基差 2021-10-08 起、仓单 2020-01-02 起、
品种持仓 2023-06-30 可取、2022-06-30 上游 5003 失败）——
但**不是无限回补**：上限由上游决定，见 `--start` 说明与 `docs/数据源补全_hithink_20261004.md`
的「边界」一节。取不到就报错，**不用空表冒充「这段没数据」**。

落库（`data/cache/futures.db`，全部带 `source='hithink_finance'` 与 `fetched_at`）
--------------------------------------------------------------------------------
  `futures_basis`                 PK `(date, thscode)`
      主连日度基差。`date` 格式 `YYYY-MM-DD`；价格/基差单位＝品种报价单位（元/吨、元/桶…，
      **随品种变**，不在这里归一化）；`*_basis_rate` 单位＝%。
      口径＝上游 `futures_basis_history(thscode)` 的**默认现货口径**（不传 `spot_indicator_id`），
      `spot_indicator_id` 列记下该默认口径的 id，便于与快照表对账。
  `futures_warehouse_receipts`   PK `(date, thscode)`
      仓单日序列。`amount` 单位＝**上游原始单位（仓单数量，随品种变）**；
      `equivalent_lots` ＝折合手数（上游给出，非本地换算）。`amount_change` ＝日增减。
  `futures_variety_positions`     PK `(date, variety_code)`
      品种层多空持仓（**不是**会员/席位排名）。`volume` 成交量、`long_position`/`short_position`
      多空持仓量、`net_position` 净持仓，单位＝手；`max_funds` 单位＝元（上游原值）。
      `*_change` ＝相对上一交易日的增减。`change_risk`/`main_change_ratio` 为上游比率（小数）。
  `futures_latest_basis_snapshot` PK `(as_of, thscode, spot_indicator_id)`
      **快照**。★同一 thscode 会出现 **2 行**（不同 `spot_indicator_id` / 不同参考现货），
      实测 144 行 / 83 个 thscode / 其中 51 个 thscode 有两行 —— PK 必须带 `spot_indicator_id`，
      否则静默丢一半。`default_value='Y'` 标记该 thscode 的默认口径（每 thscode 恰好 1 行）。
      `as_of` = **由交易日历派生的最近已收盘交易日**（禁用系统日期）。

凭据（与 `data/fetcher_hithink.py` 同源，Key 绝不落盘）
-----------------------------------------------------
  环境变量 `HITHINK_FINANCE_API_KEY` → `%APPDATA%\\hithink-finance\\credentials.env` → `FUYAO_TOKEN`。
  ★调用前必须先 pop 掉 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY`（含小写）6 个环境变量：国内源直连。

配置（`config/params.yaml::data.hithink_finance`，缺失不崩溃）
-------------------------------------------------------------
  `enabled`(True) / `futures_db`("data/cache/futures.db") /
  `futures_basis_start`("2021-10-01") / `warehouse_backfill_days`(180) /
  `positions_backfill_days`(60)

用法
----
    # 全量主连品种：基差全史 + 快照（默认动作）
    python -X utf8 data/fetch_hithink_futures.py --only basis,snapshot
    # 仓单增量（每品种从库内 max(date)+1 起；库里没有则回补最近 180 天）
    python -X utf8 data/fetch_hithink_futures.py --only warehouse
    # 品种持仓：默认只取 as_of 一天；要回补给区间
    python -X utf8 data/fetch_hithink_futures.py --only positions --start 2026-06-01 --end 2026-09-30
    python -X utf8 data/fetch_hithink_futures.py --limit 5          # 冒烟（只跑 5 个品种）
    python -X utf8 data/fetch_hithink_futures.py --stats
    python -X utf8 data/fetch_hithink_futures.py --dry-run

退出码：0 成功；2 有品种取数失败（已落的行仍然有效，明细打在 stdout）；1 前置条件不满足。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ★国内源直连：必须在 import/调用上游 toolkit 之前清掉代理（与 data/fetcher_hithink.py 同口径）
for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

VENDOR = BASE / "vendor" / "hithink-finance"
TOOLKIT = VENDOR / "python" / "toolkit" / "fuyao" / "scripts"
CST = timezone(timedelta(hours=8))
SOURCE = "hithink_finance"

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_CONFIG = {
    "enabled": True,
    "futures_db": "data/cache/futures.db",
    "futures_basis_start": "2021-10-01",     # 上游实测最早 2021-10-08；取不到会如实报错
    "warehouse_backfill_days": 180,          # 库内该 thscode 空时，回补最近 N 个日历日
    "warehouse_chunk_days": 365,             # ★仓单单次请求的区间上限（实测 6.7 年会全部 5003）
    "positions_backfill_days": 60,           # 库内空时，positions 回补最近 N 个日历日
}


def cfg() -> dict:
    """`config/params.yaml::data.hithink_finance` → 缺省兜底（文件/键缺失不抛异常）。"""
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
    """上游 toolkit 模块；缺失时抛出可读错误（不静默返回 None）。"""
    if not TOOLKIT.is_dir():
        raise RuntimeError(f"未找到 hithink-finance toolkit：{TOOLKIT}")
    path = str(TOOLKIT)
    if path not in sys.path:
        sys.path.insert(0, path)
    import fuyao_client                                          # noqa: PLC0415
    return fuyao_client


def has_api_key() -> bool:
    """上游统一 Key 是否可用（环境变量 → credentials.env → 旧变量，与 fuyao_client 同口径）。

    ★2026-11-21：本机凭据文件已不存在，过去这里会把 **整个 `futures_basis` 域**判成红色
      「更新失败」（该域此前只有同花顺这一条链）。缺凭据 = 上游受限，按 `跳过（非失败）`
      由 runner 记 no-op；基差数据另由 `akshare_lib`（`futures_spot_price`）覆盖，
      仓单/多空持仓需配 Key 后才有。
    """
    try:
        from marketdb.credentials import resolve_api_key        # noqa: PLC0415
        return bool(resolve_api_key())
    except Exception:                                            # noqa: BLE001
        import os
        return bool(os.environ.get("HITHINK_FINANCE_API_KEY")
                    or os.environ.get("FUYAO_TOKEN") or os.environ.get("API_KEY"))


def db_path() -> Path:
    p = Path(str(cfg()["futures_db"]))
    return p if p.is_absolute() else BASE / p


# ─────────────────────────── DDL（口径写在注释里） ───────────────────────────
_DDL = """
-- 主连日度基差（上游 futures_basis_history，默认现货口径）
-- date      YYYY-MM-DD（上游原样，交易日）
-- 价格/基差 单位＝该品种报价单位（元/吨、元/桶…），★随品种变，不归一化
-- *_basis_rate 单位＝%（上游原样）
CREATE TABLE IF NOT EXISTS futures_basis (
    date TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT, variety_name TEXT,
    reference_site TEXT, spot_indicator_id TEXT,
    spot_price REAL, converted_spot_price REAL, close_price REAL, settle_price REAL,
    close_basis REAL, settle_basis REAL, close_basis_rate REAL, settle_basis_rate REAL,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY (date, thscode));

-- 仓单日序列（上游 futures_warehouse_receipts）
-- amount 单位＝上游原始仓单数量（随品种变）；equivalent_lots＝上游给的折合手数
-- ★主连 thscode（RBZL.SHF）与具体合约（RB2610.SHF）返回同一序列 ⇒ 本表只按主连落，避免重复
CREATE TABLE IF NOT EXISTS futures_warehouse_receipts (
    date TEXT NOT NULL, thscode TEXT NOT NULL, ticker TEXT, name TEXT,
    amount REAL, amount_change REAL, equivalent_lots REAL,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY (date, thscode));

-- 品种层多空持仓（上游 futures_variety_positions；★品种层，不是会员/席位排名）
-- volume/long_position/short_position/net_position 单位＝手；max_funds 单位＝元
CREATE TABLE IF NOT EXISTS futures_variety_positions (
    date TEXT NOT NULL, variety_code TEXT NOT NULL, variety_name TEXT,
    volume REAL, volume_change REAL,
    long_position REAL, long_position_change REAL,
    short_position REAL, short_position_change REAL,
    net_position REAL, net_position_change REAL,
    twenty_day_avg_price REAL, change_risk REAL,
    main_close_price REAL, index_close_price REAL, main_settle_price REAL,
    main_change_ratio REAL, max_funds REAL, capital_flow REAL,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY (date, variety_code));

-- 最新基差快照：★同一 thscode 两行（不同 spot_indicator_id），PK 必须带它
-- default_value 'Y' = 该 thscode 的默认口径（每 thscode 恰好 1 行）
-- as_of = 交易日历派生的最近已收盘交易日（YYYY-MM-DD，禁用系统日期）
-- spot_publish_date 由上游给（可能是非交易日、甚至晚于 as_of，如 2026-10-02/10-04）→ 如实保留
CREATE TABLE IF NOT EXISTS futures_latest_basis_snapshot (
    as_of TEXT NOT NULL, thscode TEXT NOT NULL, spot_indicator_id TEXT NOT NULL,
    ticker TEXT, name TEXT, variety_name TEXT, reference_site TEXT,
    updated_at TEXT, spot_publish_date TEXT, default_value TEXT,
    spot_price REAL, converted_spot_price REAL, close_price REAL, settle_price REAL,
    close_basis REAL, settle_basis REAL, close_basis_rate REAL, settle_basis_rate REAL,
    average_close_basis REAL, average_settle_basis REAL,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, thscode, spot_indicator_id));
CREATE INDEX IF NOT EXISTS idx_fut_basis_code ON futures_basis(thscode, date);
CREATE INDEX IF NOT EXISTS idx_fut_wh_code ON futures_warehouse_receipts(thscode, date);
"""

BASIS_COLS = ["date", "thscode", "ticker", "name", "variety_name", "reference_site",
              "spot_indicator_id", "spot_price", "converted_spot_price", "close_price",
              "settle_price", "close_basis", "settle_basis", "close_basis_rate",
              "settle_basis_rate", "source", "fetched_at"]
WH_COLS = ["date", "thscode", "ticker", "name", "amount", "amount_change",
           "equivalent_lots", "source", "fetched_at"]
POS_COLS = ["date", "variety_code", "variety_name", "volume", "volume_change",
            "long_position", "long_position_change", "short_position",
            "short_position_change", "net_position", "net_position_change",
            "twenty_day_avg_price", "change_risk", "main_close_price",
            "index_close_price", "main_settle_price", "main_change_ratio",
            "max_funds", "capital_flow", "source", "fetched_at"]
SNAP_COLS = ["as_of", "thscode", "spot_indicator_id", "ticker", "name", "variety_name",
             "reference_site", "updated_at", "spot_publish_date", "default_value",
             "spot_price", "converted_spot_price", "close_price", "settle_price",
             "close_basis", "settle_basis", "close_basis_rate", "settle_basis_rate",
             "average_close_basis", "average_settle_basis", "source", "fetched_at"]


def open_db() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    con.executescript(_DDL)
    con.commit()
    return con


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write_scope(con: sqlite3.Connection, table: str, cols: list, rows: list,
                 where: str, params: tuple) -> tuple:
    """★幂等写入：先按 `where` 删同 scope 旧行，再插。返回 (新增行数, 删掉的旧行数)。

    为什么不是只靠 `INSERT OR REPLACE`：PK 只覆盖「本次抓到的键」。若上游某天把一行
    撤掉/改键（如 spot_indicator_id 变了），只靠 REPLACE 会把旧行留成幽灵。
    先删后插保证「一个 scope 只有一份最近一次成功抓取的完整快照」。
    只在**确实拿到新数据**时调用（空结果 → 调用方直接跳过，绝不清空已有好数据）。
    """
    old = con.execute("SELECT COUNT(*) FROM %s WHERE %s" % (table, where), params).fetchone()[0]
    con.execute("DELETE FROM %s WHERE %s" % (table, where), params)
    if rows:
        con.executemany("INSERT OR REPLACE INTO %s (%s) VALUES (%s)"
                        % (table, ",".join(cols), ",".join("?" * len(cols))), rows)
    con.commit()
    return len(rows), old


# ─────────────────────────── 交易日历（as_of） ───────────────────────────
def _cal_today() -> str:
    """今天的紧凑 `'YYYYMMDD'`（**Asia/Shanghai**）——交易日查询的**日期上界**（同 fetch_hithink_pools）。

    ★2026-10-04 第十六批（E2）：无界限的 `MAX(date)` 在官方排定表落库后会返回**未来日**，
      故上界必须显式写进 SQL。口径与 `data/trade_calendar.py::today_cst()` 一致。
    """
    import datetime as _dtc
    try:
        from zoneinfo import ZoneInfo
        return _dtc.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    except Exception:                                          # noqa: BLE001
        return (_dtc.datetime.utcnow() + _dtc.timedelta(hours=8)).strftime("%Y%m%d")


def latest_closed_trading_day() -> tuple:
    """(YYYY-MM-DD, 依据) —— 最近**已收盘**交易日。

    优先 DSHQuant 自己的 `data/cache/sector.db::trading_calendar`（列 `(date 'YYYYMMDD',
    is_trading_day)`，末行＝最近已收盘交易日；不可判未来，见 AGENTS.md），
    其次才用 hithink `calendar_trading_days()` 的 max(date)。
    **两边都取不到就抛错**（禁止用系统日期兜底：休市日会写错分区）。
    """
    cal = BASE / "data" / "cache" / "sector.db"
    if cal.exists():
        try:
            con = sqlite3.connect("file:%s?mode=ro" % cal.as_posix(), uri=True, timeout=30)
            try:
                # ★2026-10-04 第十六批（E2）：加**日期上界**（同 fetch_hithink_pools）：
                #   官方排定表落库后，无界限的 MAX(date) 会返回**未来日**。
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
    fc = client()
    days = fc.calendar_trading_days()
    if not days:
        raise RuntimeError("hithink calendar_trading_days() 返回空 → 无法确定 as_of（拒绝用系统日期）")
    s = str(max(d["date"] for d in days))[:8]
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:8]), "hithink:calendar_trading_days"


def basis_universe(fc) -> list:
    """主连品种清单 —— **从 API 读**（`futures_latest_basis()`），不硬编码。

    返回 `[{thscode, default_spot_indicator_id, name, variety_name}, ...]`（每 thscode 一条）。
    """
    snap = fc.futures_latest_basis()
    items = (snap or {}).get("item") or []
    if not items:
        raise RuntimeError("futures_latest_basis() 返回 0 行 → 上游无数据（不用空表冒充）")
    out = {}
    for it in items:
        t = it.get("thscode")
        if not t:
            continue
        rec = out.setdefault(t, {"thscode": t, "default_spot_indicator_id": None,
                                 "ticker": it.get("ticker"), "name": it.get("name"),
                                 "variety_name": it.get("variety_name"),
                                 "reference_site": it.get("reference_site")})
        if str(it.get("default_value") or "").upper() == "Y":
            rec["default_spot_indicator_id"] = it.get("spot_indicator_id")
        elif rec["default_spot_indicator_id"] is None:
            rec["default_spot_indicator_id"] = it.get("spot_indicator_id")
    return [out[t] for t in sorted(out)]


# ─────────────────────────── 1) 基差历史 ───────────────────────────
def sync_basis(fc, con, universe: list, errors: list, dry: bool) -> int:
    now = _now()
    n_all = 0
    for u in universe:
        t = u["thscode"]
        try:
            r = fc.futures_basis_history(t)
        except Exception as e:                                    # noqa: BLE001
            errors.append("basis %s: %s %s" % (t, type(e).__name__, str(e)[:120]))
            print("  [失败] basis %s: %s %s" % (t, type(e).__name__, str(e)[:120]))
            continue
        items = (r or {}).get("item") or []
        if not items:
            errors.append("basis %s: 0 行" % t)
            print("  [失败] basis %s: 上游 0 行" % t)
            continue
        # 列顺序见 BASIS_COLS；ticker/name/variety_name 取自 `futures_latest_basis()` 快照元数据
        # （`futures_basis_history` 的 item 只给数值列，没有名称字段）
        rows = [(i.get("date"), t, u.get("ticker"), u.get("name"), u.get("variety_name"),
                 u.get("reference_site"), u.get("default_spot_indicator_id"),
                 i.get("spot_price"), i.get("converted_spot_price"), i.get("close_price"),
                 i.get("settle_price"), i.get("close_basis"), i.get("settle_basis"),
                 i.get("close_basis_rate"), i.get("settle_basis_rate"), SOURCE, now)
                for i in items]
        if dry:
            print("  [dry-run] basis %s → %d 行（%s~%s）" % (t, len(rows),
                                                            items[0].get("date"), items[-1].get("date")))
            continue
        n, old = _write_scope(con, "futures_basis", BASIS_COLS, rows, "thscode=?", (t,))
        n_all += n
        print("  [入库] futures_basis %s → %d 行（%s~%s，替换旧 %d 行）"
              % (t, n, items[0].get("date"), items[-1].get("date"), old))
    return n_all


# ─────────────────────────── 2) 仓单 ───────────────────────────
def sync_warehouse(fc, con, universe: list, errors: list, dry: bool,
                   start: str = "", end: str = "", no_data: list | None = None) -> int:
    """仓单增量。★区分三种「没拿到」（绝不混为一谈、也绝不静默）：
      · 上游**抛异常** → `errors`（真故障，退出码 2）
        ★例外：错误信息含 `code=5003`（上游「该品种无此数据」）→ 归 `no_data` 并**原文打印**，
          实测 `LRZL.CZC`（粳稻）每次都回 5003；若大面积出现，`no_data` 超阈值会被**升格为 errors**。
      · 库内该 thscode **本来有行**、这次增量窗口 0 行 → `no_new`（＝这段确实没有新增，正常）
      · 库内该 thscode **从来没见过行**、回补窗口 0 行 → `no_data`（结构性无仓单：股指期货等）

    ★**必须分块**（`warehouse_chunk_days`，默认 365 天）：实测一次要 6.7 年（2020-01-01~2026-09-30）
      时**全部 74 个品种都回 `code=5003`**（上游把「区间太长」伪装成「无此数据」）；
      1 年区间（2020-01-01~2020-12-31）正常返回 243 行。故这里按 ≤365 天切片逐段取。
    """
    now = _now()
    c = cfg()
    no_data = no_data if no_data is not None else []
    no_new = []                                                   # type: list
    n_all = 0
    end = end or latest_closed_trading_day()[0]
    for u in universe:
        t = u["thscode"]
        had_rows = False
        if start:
            a = start
        else:
            row = con.execute("SELECT MAX(date), COUNT(*) FROM futures_warehouse_receipts "
                              "WHERE thscode=?", (t,)).fetchone()
            had_rows = bool(row and row[1])
            if row and row[0]:
                a = (datetime.strptime(str(row[0])[:10], "%Y-%m-%d")
                     + timedelta(days=1)).strftime("%Y-%m-%d")
            else:
                a = (datetime.strptime(end, "%Y-%m-%d")
                     - timedelta(days=int(c["warehouse_backfill_days"]))).strftime("%Y-%m-%d")
        if a > end:
            print("  [跳过] warehouse %s：库内已到 %s（≥ as_of %s）" % (t, a, end))
            continue
        got, n_code, fails = 0, 0, []
        for w0, w1 in _chunk_range(a, end, int(c.get("warehouse_chunk_days", 365))):
            try:
                r = fc.futures_warehouse_receipts(t, w0, w1)
            except Exception as e:                                # noqa: BLE001
                msg = "%s %s" % (type(e).__name__, str(e)[:120])
                fails.append("warehouse %s %s~%s: %s" % (t, w0, w1, msg))
                print("  [失败/上游无此数据] warehouse %s %s~%s: %s（原文照抄，未静默）"
                      % (t, w0, w1, msg))
                continue
            items = (r or {}).get("item") or []
            if not items:
                n_code += 1
                continue
            rows = [(i.get("date"), t, None, u.get("name"), i.get("amount"), i.get("amount_change"),
                     i.get("equivalent_lots"), SOURCE, now) for i in items]
            if dry:
                print("  [dry-run] warehouse %s %s~%s → %d 行（%s~%s）"
                      % (t, w0, w1, len(rows), items[0].get("date"), items[-1].get("date")))
                got += len(rows)
                continue
            n, old = _write_scope(con, "futures_warehouse_receipts", WH_COLS, rows,
                                  "thscode=? AND date>=? AND date<=?",
                                  (t, items[0].get("date"), items[-1].get("date")))
            got += n
            n_all += n
            if len(items) or old:
                print("  [入库] futures_warehouse_receipts %s %s~%s → %d 行（替换旧 %d 行）"
                      % (t, w0, w1, n, old))
        if got == 0:
            detail = "warehouse %s %s~%s" % (t, a, end)
            if fails:
                # ★5003 = 上游「该品种无此数据」（含「区间过长」伪装），照抄；其他异常才是 errors
                if all("5003" in f for f in fails):
                    no_data.extend(fails)
                    print("  [上游无此数据] %s：全部片段 5003（该品种无仓单序列）" % detail)
                else:
                    errors.extend(fails)
                    print("  [失败] %s：%d 个片段异常" % (detail, len(fails)))
            elif n_code:
                if had_rows:
                    no_new.append(detail)
                    print("  [无新增] %s：上游 0 行（库内已有行 ⇒ 该窗口确无新增）" % detail)
                else:
                    no_data.append(detail)
                    print("  [上游无此数据] %s：上游 0 行（该品种无仓单序列，如股指期货）" % detail)
    # ★阈值守卫：结构性 no_data 若一次性大面积出现（>30% 品种），那不是「这些品种本来就没有」，
    #   而是**上游故障**被伪装成空结果 ⇒ 一律升格为 errors（宁可多报，不粉饰）。
    if no_data and len(no_data) > max(3, int(0.3 * len(universe))):
        for x in no_data:
            errors.append("warehouse(升格：no_data 占比过高，疑似上游故障) " + x)
        print("  [警告] warehouse no_data 达 %d/%d（>30%%）→ 全部升格为 errors"
              % (len(no_data), len(universe)))
        no_data = []
    if no_new:
        print("  [无新增] %d 个品种在增量窗口内上游 0 行（非故障）：%s"
              % (len(no_new), ",".join(x.split()[1] for x in no_new)))
    return n_all


def _chunk_range(a: str, b: str, days: int) -> list:
    """把 [a,b] 切成 ≤`days` 天的片段（含端点），返回 [(w0,w1), ...]。"""
    d0 = datetime.strptime(a[:10], "%Y-%m-%d").date()
    d1 = datetime.strptime(b[:10], "%Y-%m-%d").date()
    out, cur = [], d0
    while cur <= d1:
        end = min(cur + timedelta(days=int(days) - 1), d1)
        out.append((cur.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
        cur = end + timedelta(days=1)
    return out


# ─────────────────────────── 3) 品种持仓 ───────────────────────────
def trading_days_between(a: str, b: str) -> list:
    """[a,b] 内的交易日（来自 sector.db::trading_calendar；读不到则抛错，不猜）。"""
    cal = BASE / "data" / "cache" / "sector.db"
    if not cal.exists():
        raise RuntimeError("sector.db::trading_calendar 不可用 → 无法枚举交易日（拒绝按日历日猜）")
    con = sqlite3.connect("file:%s?mode=ro" % cal.as_posix(), uri=True, timeout=30)
    try:
        rows = [r[0] for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 AND date>=? AND date<=? "
            "ORDER BY date", (a.replace("-", ""), b.replace("-", "")))]
    finally:
        con.close()
    return ["%s-%s-%s" % (s[:4], s[4:6], s[6:8]) for s in rows]


def sync_positions(fc, con, errors: list, dry: bool, start: str = "", end: str = "") -> int:
    now = _now()
    end = end or latest_closed_trading_day()[0]
    if start:
        days = trading_days_between(start, end)
        if not days:
            raise RuntimeError("区间 %s~%s 内没有交易日（sector.db::trading_calendar）" % (start, end))
    else:
        days = [end]
    n_all = 0
    for d in days:
        try:
            r = fc.futures_variety_positions(d)
        except Exception as e:                                    # noqa: BLE001
            errors.append("positions %s: %s %s" % (d, type(e).__name__, str(e)[:120]))
            print("  [失败] positions %s: %s %s" % (d, type(e).__name__, str(e)[:120]))
            continue
        items = (r or {}).get("item") or []
        if not items:
            errors.append("positions %s: 0 行" % d)
            print("  [失败] positions %s: 上游 0 行" % d)
            continue
        rows = []
        for i in items:
            rows.append((i.get("date") or d, i.get("variety_code"), i.get("variety_name"),
                         i.get("volume"), i.get("volume_change"), i.get("long_position"),
                         i.get("long_position_change"), i.get("short_position"),
                         i.get("short_position_change"), i.get("net_position"),
                         i.get("net_position_change"), i.get("twenty_day_avg_price"),
                         i.get("change_risk"), i.get("main_close_price"),
                         i.get("index_close_price"), i.get("main_settle_price"),
                         i.get("main_change_ratio"), i.get("max_funds"), i.get("capital_flow"),
                         SOURCE, now))
        if dry:
            print("  [dry-run] positions %s → %d 行" % (d, len(rows)))
            continue
        n, old = _write_scope(con, "futures_variety_positions", POS_COLS, rows,
                              "date=?", (rows[0][0],))
        n_all += n
        print("  [入库] futures_variety_positions %s → %d 行（替换旧 %d 行）" % (d, n, old))
    return n_all


# ─────────────────────────── 4) 最新基差快照 ───────────────────────────
def sync_snapshot(fc, con, errors: list, dry: bool, as_of: str = "") -> int:
    as_of = as_of or latest_closed_trading_day()[0]
    now = _now()
    snap = fc.futures_latest_basis()
    items = (snap or {}).get("item") or []
    if not items:
        raise RuntimeError("futures_latest_basis() 返回 0 行 → 上游无数据（不用空表冒充）")
    rows = [(as_of, i.get("thscode"), str(i.get("spot_indicator_id") or ""), i.get("ticker"),
             i.get("name"), i.get("variety_name"), i.get("reference_site"), i.get("updated_at"),
             i.get("spot_publish_date"), i.get("default_value"), i.get("spot_price"),
             i.get("converted_spot_price"), i.get("close_price"), i.get("settle_price"),
             i.get("close_basis"), i.get("settle_basis"), i.get("close_basis_rate"),
             i.get("settle_basis_rate"), i.get("average_close_basis"),
             i.get("average_settle_basis"), SOURCE, now) for i in items]
    if dry:
        print("  [dry-run] latest_basis_snapshot as_of=%s → %d 行" % (as_of, len(rows)))
        return 0
    n, old = _write_scope(con, "futures_latest_basis_snapshot", SNAP_COLS, rows,
                          "as_of=?", (as_of,))
    print("  [入库] futures_latest_basis_snapshot as_of=%s → %d 行（%d 个 thscode，替换旧 %d 行）"
          % (as_of, n, len({r[1] for r in rows}), old))
    return n


# ─────────────────────────── stats ───────────────────────────
def stats(con: sqlite3.Connection) -> None:
    print("[统计] 实测时间 %s  db=%s" % (_now(), db_path()))
    pairs = [("futures_basis", "date", "thscode"),
             ("futures_warehouse_receipts", "date", "thscode"),
             ("futures_variety_positions", "date", "variety_code"),
             ("futures_latest_basis_snapshot", "as_of", "thscode")]
    for t, d, k in pairs:
        try:
            n, mn, mx, keys = con.execute(
                "SELECT COUNT(*), MIN(%s), MAX(%s), COUNT(DISTINCT %s) FROM %s"
                % (d, d, k, t)).fetchone()
        except sqlite3.OperationalError:
            print("  %s: 表不存在" % t)
            continue
        print("  %s: 行=%d  %s=%s~%s  去重 %s=%d" % (t, n, d, mn, mx, k, keys))
    try:
        print("  futures_basis 覆盖品种 = %d" % con.execute(
            "SELECT COUNT(DISTINCT thscode) FROM futures_basis").fetchone()[0])
        print("  futures_latest_basis_snapshot 覆盖品种 = %d（其中双口径 %d）" % (
            con.execute("SELECT COUNT(DISTINCT thscode) FROM futures_latest_basis_snapshot").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM (SELECT thscode FROM futures_latest_basis_snapshot "
                        "GROUP BY as_of, thscode HAVING COUNT(*)>1)").fetchone()[0]))
    except sqlite3.OperationalError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="hithink 期货基差/仓单/品种持仓 → data/cache/futures.db")
    ap.add_argument("--only", default="basis,warehouse,positions,snapshot",
                    help="逗号分隔：basis,warehouse,positions,snapshot")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个主连品种（冒烟）")
    ap.add_argument("--start", default="", help="回补起点 YYYY-MM-DD（warehouse/positions）")
    ap.add_argument("--end", default="", help="回补终点 YYYY-MM-DD（默认=最近已收盘交易日）")
    ap.add_argument("--as-of", default="", help="显式覆盖快照 as_of（默认由交易日历派生）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    con = open_db()
    try:
        if args.stats:
            stats(con)
            return 0

        if not cfg()["enabled"]:
            print("[退出] config/params.yaml::data.hithink_finance.enabled=False")
            return 0
        if not has_api_key():
            print("[缺少凭据] 未配置 HITHINK_FINANCE_API_KEY（或 %APPDATA%\\hithink-finance\\credentials.env）")
            print("           申请入口 https://fuyao.aicubes.cn/admin/ ；基差由 akshare_lib 备用源覆盖")
            print("[跳过源] 同花顺期货基差/仓单/持仓本次不适用（缺凭据）→ 交给链路下一源")
            return 0

        if args.as_of:
            as_of = str(args.as_of)[:10]
            print("[警告] --as-of 显式覆盖 = %s（非交易日历派生，请自证是交易日）" % as_of)
        else:
            as_of, basis = latest_closed_trading_day()
            print("[as_of] 最近已收盘交易日 = %s（依据 %s；**不用系统日期**）" % (as_of, basis))

        fc = client()
        uni = basis_universe(fc)
        if args.limit:
            uni = uni[:args.limit]
        print("[品种池] 主连 %d 个（来自 futures_latest_basis()，非硬编码）" % len(uni))

        want = {s.strip() for s in args.only.split(",") if s.strip()}
        errors = []                                               # type: list
        no_data = []                                              # type: list
        t0 = time.time()
        total = 0
        if "snapshot" in want:
            total += sync_snapshot(fc, con, errors, args.dry_run, as_of)
        if "basis" in want:
            total += sync_basis(fc, con, uni, errors, args.dry_run)
        if "warehouse" in want:
            total += sync_warehouse(fc, con, uni, errors, args.dry_run, args.start, args.end,
                                    no_data)
        if "positions" in want:
            total += sync_positions(fc, con, errors, args.dry_run, args.start, args.end)

        print("[结果] as_of=%s 本次写入 %d 行 耗时 %.1fs db=%s" % (as_of, total, time.time() - t0,
                                                                 db_path()))
        stats(con)
        if no_data:
            print("[上游无此类数据] %d 个品种（正常返回 0 行，非故障）：%s"
                  % (len(no_data), ",".join(x.split()[1] for x in no_data)))
        if errors:
            print("[失败明细] %d 条：" % len(errors))
            for e in errors[:40]:
                print("   -", e)
            return 2
        return 0
    finally:
        con.close()


# 别名（供 fallback / 外部调用时使用易读名）
sync_varieties_positions = sync_positions


if __name__ == "__main__":
    raise SystemExit(main())

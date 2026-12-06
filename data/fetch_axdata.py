# -*- coding: utf-8 -*-
"""data/fetch_axdata.py — AxData（第十三批）落库写入器 ★2026-10-04 新增

为什么需要它
============
「数据源软件」的 `datasource/adapters/axdata_lib.py` 从 **AxData**（PyPI 包 `axdata`，其前身就是
本项目第八批已整合的 `eltdx`）取到了四块**本项目此前零覆盖**的数据：
公司治理（质押/担保/诉讼/高管持股变动）、机构投资评级、行业静态市盈率、**时点化股票池**。
本脚本**只读**那些 store parquet → 写 DSHQuant 的 SQLite（★**注意**：只有 `analyst_rating` / `industry_pe` / `listing_lifecycle` 能靠 store 完整重灌；`pledge`/`guarantee`/`lawsuit` 的 store 是**整文件覆盖**、只保留**最近一次窗口**（实测 39/72/1，而库内 744/868/51）⇒ **这三张表以库为事实来源**，要回补必须重新取数。详见 docs/数据源补全_AxData_20261004.md §3.9）。

★分工铁律：**取数在「数据源软件」，DSHQuant 只做落库**（本脚本不自己发任何请求）。

落表（`data/cache/cninfo_market.db`，**新库**，不动任何既有库）
================================================================
| 表 | store 源 | PK | 说明 |
|---|---|---|---|
| `pledge_cninfo` | corp_governance/axdata_pledge | `(row_key)` | 股权质押（按统计日） |
| `guarantee_cninfo` | corp_governance/axdata_guarantee | `(announcement_period, symbol)` | 对外担保（按公告区间） |
| `lawsuit_cninfo` | corp_governance/axdata_lawsuit | `(announcement_period, symbol)` | 公司诉讼 |
| `mgmt_hold_change_cninfo` | corp_governance/axdata_mgmt_hold_change | `(announcement_date, symbol, executive_name, change_type, end_date)` | 高管持股变动明细 |
| `analyst_rating_cninfo` | analyst_rating/axdata_rating | `(publish_date, symbol, institution_short_name, analyst_name, rating)` | 机构投资评级 |
| `industry_pe_cninfo` | industry_pe/axdata_industry_pe | `(change_date, classification, industry_code)` | 行业静态市盈率 |
| `listing_lifecycle` | listing_lifecycle/axdata_listing | `(trade_date, symbol)` | **时点化股票池**（交易所官方） |

★**每张表都保留了上游的 `instrument_id`（带后缀，如 `300751.SZ`）**：本仓 `bars.db::daily_bar.code`
就是这种带后缀写法（裸 6 位查询**不报错但 0 行**，见 AGENTS.md 的踩坑记录）⇒ 保住这一列，
消费方**不必再自己拼后缀**；`symbol`（纯 6 位）同时保留，两种写法都在。

★★主键是**实测出来**的，不是猜的（每次运行都会用 `_assert_pk_unique` 再验一遍，违反即**判失败**）
--------------------------------------------------------------------------------------------
· `guarantee_cninfo` / `lawsuit_cninfo`：`(announcement_period, symbol)` **dup=0**（796 / 50 行）✓
· `mgmt_hold_change_cninfo`：五列键 **dup=0**（1,035 行）；★**去掉 `end_date` 就 dup=39**
  ⇒ `end_date`（本期截止日）是**必须的**区分列，不是可选装饰。
· `analyst_rating_cninfo`：五列键 **dup=0**（扩窗到整月后 4,359 行）✓
· `listing_lifecycle`：`(trade_date, symbol)` **dup=0**（2026-09-30 单日 5,572 行）✓。
· ★★`industry_pe_cninfo`：**PK 里不能放可空列**。初版 PK 含 `industry_level`，而实测该列有
  **10 行为 NULL**（证监会口径的制造业二级码 `CA/CB/…/CJ`）⇒ 那 10 行（占 413 行的 2.4%）
  会被当"空主键"**静默丢掉**。改成 `(change_date, classification, industry_code)` 后
  **dup=0**，`industry_level` 降级为可空数据列 —— 这正是本仓
  「NULL 在 SQLite PK 里不去重 ⇒ 假主键」那条纪律的又一次实证（自测第 ④ 组会再拦一遍）。
· ★★`pledge_cninfo`：**上游没有自然键** —— 实测 `(stat_date, symbol, pledgor, pledgee)` 在
  744 行里 **dup=144**（同一统计日、同一股东、同一质权人可以有**多笔**质押；最极端的
  `300751 迈为股份 / 周剑 / 华泰证券(上海)资产管理` 单日 **14 行**）；
  再加 `pledged_shares` 仍 dup=59、再加 `pledged_total_share_pct` 仍 dup=4；
  只有 `pledge_event`（**数百字自由文本**）才 dup=0 —— 但拿长文本做 PK 太脆
  ⇒ 按本仓先例（`lhb_full.db::lhb_dept_daily`）改用 **`row_key` = 全部业务字段的 sha1**
  （既不按单列去重、也不求和；上游文本若改写会得到新 key，这是**已知代价**，与 lhb_dept_daily 同类）。
  ★`row_key` 恒非空 ⇒ **不能只查 PK**，故另设 `require_cols=["stat_date","symbol"]`：
  时间轴或主体为空的行**照样跳过**并计数（自测第 ④ 组盯这条）。

口径纪律（**别记错**）
======================
· **日期一律落 `YYYY-MM-DD`**（与 `bars.db::daily_bar` / `north_flow_daily` / `lhb_org_daily` 一致；
  上游给的是 `YYYYMMDD`，本脚本统一转 ISO）。★例外：`announcement_period` 是**上游区间文本**
  （形如 `2026-01-01---2026-09-30`），**原样保留**不解析。
· **单位**（已在适配器侧用内部恒等式反算验证）：`pledged_shares`＝**万股**；
  `beginning/ending_holding_shares`＝**万股**、`change_shares`＝**股**；
  `guarantee_amount` / `parent_equity` / `lawsuit_amount`＝**万元**；
  `total_market_value_static` / `net_profit_static`＝**亿元**。**原样落库不做换算**。
· **禁止 `fillna(0)`**：这些表里 NULL 表示"上游没给"（如 `released_pledge_shares` 实测大面积为空），
  不是 0；填 0 会把"没披露"变成"披露了 0 元"。
· `announcement_period` 是**区间**、`stat_date` 是**时点**：质押表按日、担保/诉讼表按区间，
  **两类的时间轴不同**，跨表 join 前先看列名。

★★两条"不再静默"的写前硬校验（直接采纳 AxData 框架审计里的可取项）
====================================================================
1. **禁止静默裁列**：AxData 的 `storage.write_core_table` 会**静默丢弃非 schema 列**；
   本脚本相反 —— 声明的列**必须**都在 parquet 里（缺一列即**判失败**），
   parquet 里多出来的业务列会**如实打印**（不静默丢）。
2. **落盘账本**：每次 upsert 回报 `rows_before → written / new → rows_after`
   （AxData `downloader_engine` 的 `rows_before/rows_written/rows_after` 同款），
   重跑幂等即 `new=0`。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_axdata.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_axdata.py --from-store        # 只灌 parquet 已有内容
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_axdata.py --only listing       # 单表
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_axdata.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_axdata.py --force             # 忽略增量跳过

★**增量**：本脚本被 `dshquant_map.yaml` 的 **4 个域共用**，而 runner 调写入器**不带参数**
⇒ 每跑一个域都会重灌全部 7 表（含 1,505,255 行的 `listing_lifecycle`）。故按
**store 文件 mtime + 库内行数**判断"这次没变就跳过"（台账存 `_sync_state` 元数据表）；
`--force` 强制重灌。★"库内行数也一致"这条是护栏：库被删/被截断后只比 mtime 会跳过不该跳的。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent               # D:\DEEPSEEK\DSHQuant
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.axdata_source import AxData, AxDataSourceError, TABLES as SRC_TABLES  # noqa: E402

DB = BASE / "data" / "cache" / "cninfo_market.db"
SOURCE = "axdata"

PROV = ("_interface", "_query_date", "_fetched_at")          # 适配器加的溯源列，不进 SQLite

# 表名 → 规格。`cols` 的顺序即建表顺序；`src` 是 data/axdata_source.py 的逻辑数据集名。
SPECS: dict[str, dict] = {
    "pledge_cninfo": {
        "src": "pledge",
        "pk": ["row_key"],
        # ★★主键是 row_key（业务字段 sha1），但**业务前置条件**另有要求：stat_date 是时间轴、
        #   symbol 是主体；两者缺一的行没有消费价值 ⇒ 用 require_cols 跳过（初版只查 PK，
        #   而 row_key 恒非空 ⇒ 这条保护形同虚设，自测第 ④ 组抓出）。
        "require_cols": ["stat_date", "symbol"],
        "key_cols": ["instrument_id", "symbol", "exchange", "stat_date", "name",
                     "announcement_date", "pledgor", "pledgee", "pledged_shares",
                     "pledged_total_share_pct", "released_pledge_shares", "pledge_event",
                     "cumulative_pledge_total_share_pct"],
        "cols": ["row_key", "instrument_id", "symbol", "exchange", "stat_date", "name",
                 "announcement_date", "pledgor", "pledgee", "pledged_shares",
                 "pledged_total_share_pct", "released_pledge_shares", "pledge_event",
                 "cumulative_pledge_total_share_pct"],
    },
    "guarantee_cninfo": {
        "src": "guarantee",
        "pk": ["announcement_period", "symbol"],
        "cols": ["instrument_id", "symbol", "exchange", "name", "announcement_period",
                 "guarantee_count", "guarantee_amount", "parent_equity",
                 "guarantee_amount_net_asset_pct"],
    },
    "lawsuit_cninfo": {
        "src": "lawsuit",
        "pk": ["announcement_period", "symbol"],
        "cols": ["instrument_id", "symbol", "exchange", "name", "announcement_period",
                 "lawsuit_count", "lawsuit_amount"],
    },
    "mgmt_hold_change_cninfo": {
        "src": "mgmt_hold_change",
        "pk": ["announcement_date", "symbol", "executive_name", "change_type", "end_date"],
        "cols": ["instrument_id", "symbol", "exchange", "name", "change_type", "end_date",
                 "announcement_date", "executive_name", "director_supervisor_senior_name",
                 "director_supervisor_senior_position", "changer_relation",
                 "beginning_holding_shares", "ending_holding_shares", "change_shares",
                 "change_ratio", "average_price", "ending_market_value", "change_reason",
                 "data_source"],
    },
    "analyst_rating_cninfo": {
        "src": "rating",
        "pk": ["publish_date", "symbol", "institution_short_name", "analyst_name", "rating"],
        "cols": ["instrument_id", "symbol", "exchange", "name", "publish_date",
                 "institution_short_name", "analyst_name", "rating", "is_first_rating",
                 "rating_change", "previous_rating", "target_price_low", "target_price_high"],
    },
    "industry_pe_cninfo": {
        "src": "industry_pe",
        # ★★**PK 里不能放可空列**（两个坑：① 本模块 `_norm()` 的"PK 列空即跳行"护栏会把整行丢掉；
        #   ② 若没护栏，SQLite 复合 PK 允许 NULL 且**不去重** ⇒ 重跑累积重复行）：
        #   初版 PK 含 `industry_level`，而实测该列有 **10 行为 NULL**
        #   （证监会口径的制造业二级码 CA/CB/…/CJ）⇒ 那 10 行会被当"空主键"**静默丢掉**
        #   （本仓纪律：NULL 在 SQLite PK 里不去重 ⇒ 假主键）。改 3 列键后
        #   `(change_date, classification, industry_code)` 实测 **dup=0**（413 行）✓；
        #   `industry_level` 降级为**可空数据列**。
        "pk": ["change_date", "classification", "industry_code"],
        "cols": ["change_date", "classification", "industry_level", "industry_code",
                 "industry_name", "company_count", "included_company_count",
                 "total_market_value_static", "net_profit_static", "static_pe_weighted",
                 "static_pe_median", "static_pe_mean"],
    },
    "listing_lifecycle": {
        "src": "listing",
        "pk": ["trade_date", "symbol"],
        "cols": ["trade_date", "instrument_id", "symbol", "exchange", "name", "market",
                 "list_date", "delist_date", "listing_status"],
    },
}

# 需要归一成 ISO(YYYY-MM-DD) 的日期列
DATE_COLS = {"stat_date", "announcement_date", "end_date", "publish_date", "change_date",
             "trade_date", "list_date", "delist_date"}
# 数值列（其余按文本）
NUM_COLS = {"pledged_shares", "pledged_total_share_pct", "released_pledge_shares",
            "cumulative_pledge_total_share_pct", "guarantee_count", "guarantee_amount",
            "parent_equity", "guarantee_amount_net_asset_pct", "lawsuit_count", "lawsuit_amount",
            "beginning_holding_shares", "ending_holding_shares", "change_shares", "change_ratio",
            "average_price", "ending_market_value", "target_price_low", "target_price_high",
            "industry_level", "company_count", "included_company_count",
            "total_market_value_static", "net_profit_static", "static_pe_weighted",
            "static_pe_median", "static_pe_mean"}
# 整数列（数值里需要落成 INT 的）
INT_COLS = {"company_count", "included_company_count", "industry_level", "guarantee_count",
            "lawsuit_count"}

EXTRA = ("source", "updated_at")

# ★★元数据表（本仓惯例：`_` 前缀是"怎么读"而不是"读什么"，不进数据集清单）——
#   记录"某表上次是从**哪个 store mtime / 多少行**同步来的"，用于**增量跳过**。
#   为什么必须要有它：本脚本被**4 个域**共用（`dshquant_map.yaml` 的 writers 里 4 条都指向它），
#   而 runner 调写入器时**不带参数** ⇒ 每跑一个域都会重灌**全部 7 表**（含 1,505,255 行的
#   `listing_lifecycle`）。实测一次全量重灌约数十秒，日更链里跑 4 次纯属浪费。
#   ⇒ 按 store 文件 mtime + 行数判断"这个源没变就跳过"（`--force` 可强制重灌）。
META_TABLE = "_sync_state"


class AxWriteError(RuntimeError):
    pass


def _store_stat(src: AxData, table: str, spec: dict) -> tuple[float, int]:
    """store parquet 的 (mtime, 行数)。缺文件时由 `src.read` 抛错，这里假定文件已存在。"""
    p = src.path(spec["src"])
    return (p.stat().st_mtime, -1)


def _meta_ready(con: sqlite3.Connection) -> None:
    con.execute(f'CREATE TABLE IF NOT EXISTS "{META_TABLE}" ('
                'table_name TEXT PRIMARY KEY, store_mtime REAL, store_rows INTEGER, '
                'rows_after INTEGER, synced_at TEXT)')
    con.commit()


def _unchanged(con: sqlite3.Connection, table: str, mtime: float, rows_after: int) -> dict | None:
    """store 未变 **且** 库内行数与上次一致 → 返回上次台账，否则 None（需要同步）。"""
    try:
        row = con.execute(f'SELECT store_mtime, store_rows, rows_after, synced_at '
                          f'FROM "{META_TABLE}" WHERE table_name=?', (table,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    prev_mtime, prev_store_rows, prev_after, ts = row
    # ★"库内行数没变"这条是护栏：库被删/被截断后状态表若还在，只比 mtime 会**跳过不该跳的**。
    if abs(float(prev_mtime) - float(mtime)) < 1e-6 and int(prev_after) == int(rows_after):
        return {"store_mtime": prev_mtime, "store_rows": prev_store_rows,
                "rows_after": prev_after, "synced_at": ts}
    return None


def _mark_synced(con: sqlite3.Connection, table: str, mtime: float, store_rows: int,
                 rows_after: int) -> None:
    con.execute(f'INSERT OR REPLACE INTO "{META_TABLE}" '
                '(table_name, store_mtime, store_rows, rows_after, synced_at) VALUES (?,?,?,?,?)',
                (table, float(mtime), int(store_rows), int(rows_after), _now()))
    con.commit()


# ---------------------------------------------------------------- 归一
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _iso(v) -> str | None:
    """`YYYYMMDD` / `YYYY-MM-DD` → `YYYY-MM-DD`；**其它一律 None**。

    ★★严格性是必需的：初版写成"去掉分隔符后取前 8 位"，于是上游的**区间文本**
    `2026-09-30---2026-12-31` 会被**静默解析成起点 `2026-09-30`** —— 本仓已有
    `NOTICE_DATE` 一类的教训（把"最新公告日"当成"首次披露日"）。自测第 ② 组专门盯这条。
    """
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    if len(s) == 10 and s[4] in "-/." and s[7] in "-/." and \
            s[:4].isdigit() and s[5:7].isdigit() and s[8:10].isdigit():
        return f"{s[:4]}-{s[5:7]}-{s[8:10]}"
    return None


def _txt(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v != v:                       # NaN
        return None
    s = str(v).strip()
    return s or None


def _num(v):
    if v is None:
        return None
    if isinstance(v, float) and v != v:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _norm(rec: dict, spec: dict) -> tuple | None:
    """按 spec['cols'] 取值 → 归一后的元组。**PK 里任何一列为空即整行跳过**（假主键防护）。"""
    row_key_cols = spec.get("key_cols")
    if row_key_cols:
        raw = json.dumps([_txt(rec.get(c)) for c in row_key_cols], ensure_ascii=False)
        rec = dict(rec, row_key=hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32])
    vals = []
    for c in spec["cols"]:
        v = rec.get(c)
        if c in DATE_COLS:
            v = _iso(v)
        elif c in INT_COLS:
            f = _num(v)
            v = None if f is None else int(f)
        elif c in NUM_COLS:
            v = _num(v)
        else:
            v = _txt(v)
        vals.append(v)
    for c in (spec.get("require_cols") or spec["pk"]):
        i = spec["cols"].index(c)
        if vals[i] in (None, ""):
            # ★NULL 在 SQLite 的 PK 里**不去重**（= 假主键），必须挡在写之前。
            return None
    return tuple(vals)


def _assert_columns(table: str, spec: dict, df) -> list[str]:
    """声明的列必须都在 parquet 里；返回"多出来的业务列"（打印用，不静默丢）。"""
    have = set(df.columns)
    synthesized = {"row_key"} if spec.get("key_cols") else set()
    miss = [c for c in spec["cols"] if c not in have and c not in synthesized]
    if miss:
        raise AxWriteError(
            f"{table}: store parquet 缺少声明列 {miss} —— 上游字段变了。"
            f"**拒绝静默裁列**：请先核对 datasource/adapters/axdata_lib.py 的列映射与本文件 SPECS。"
            f"（实际列：{sorted(have)}）")
    extra = sorted(c for c in have if c not in set(spec["cols"]) and c not in PROV)
    return extra


def _assert_pk_unique(table: str, spec: dict, rows: list[tuple]) -> None:
    idx = [spec["cols"].index(c) for c in spec["pk"]]
    seen: dict[tuple, int] = {}
    for r in rows:
        k = tuple(r[i] for i in idx)
        seen[k] = seen.get(k, 0) + 1
    dup = {k: n for k, n in seen.items() if n > 1}
    if dup:
        sample = list(dup.items())[:3]
        raise AxWriteError(
            f"{table}: 主键 {spec['pk']} **不唯一**（{len(dup)} 组重复，最多 {max(dup.values())} 行）"
            f"—— 拒绝写入（否则 INSERT OR REPLACE 会**静默丢行**）。样例：{sample}")
    return None


def _ensure_schema(con: sqlite3.Connection) -> None:
    for table, spec in SPECS.items():
        cols = list(spec["cols"]) + [c for c in EXTRA if c not in spec["cols"]]
        defs = []
        for c in cols:
            if c == "row_key":
                typ = "TEXT NOT NULL"
            elif c in spec["pk"]:
                typ = "TEXT NOT NULL" if c in DATE_COLS or c not in NUM_COLS else "REAL NOT NULL"
            elif c in INT_COLS:
                typ = "INTEGER"
            elif c in NUM_COLS:
                typ = "REAL"
            else:
                typ = "TEXT"
            defs.append(f'"{c}" {typ}')
        pk = ", ".join(f'"{c}"' for c in spec["pk"])
        con.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(defs)}, PRIMARY KEY ({pk}))')
    con.commit()


def _count(con: sqlite3.Connection, table: str) -> int:
    try:
        return int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    except sqlite3.OperationalError:
        return 0


def _upsert(con: sqlite3.Connection, table: str, spec: dict, rows: list[tuple],
            dry: bool) -> tuple[int, int, int]:
    """→ (rows_before, written, new)。"""
    def _n() -> int:
        try:
            return int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        except sqlite3.OperationalError:
            return 0
    if not rows:
        return (_n(), 0, 0)
    before = _n()
    if dry:
        return (before, len(rows), 0)
    cols = list(spec["cols"]) + [c for c in EXTRA if c not in spec["cols"]]
    payload = [r + (SOURCE, _now()) for r in rows]
    ph = ",".join("?" * len(cols))
    con.executemany(
        f'INSERT OR REPLACE INTO "{table}" ({",".join(chr(34)+c+chr(34) for c in cols)}) '
        f"VALUES ({ph})", payload)
    con.commit()
    return (before, len(payload), _n() - before)


# ---------------------------------------------------------------- 主流程
def sync(only: list[str] | None = None, dry: bool = False, store: str | None = None,
         force: bool = False) -> dict:
    src = AxData(store) if store else AxData()
    out: dict = {"ts": _now(), "db": str(DB), "store": str(src.store), "tables": {}}
    con = sqlite3.connect(str(DB))
    try:
        _ensure_schema(con)
        _meta_ready(con)
        for table, spec in SPECS.items():
            if only and table not in only:
                continue
            rec: dict = {"src": spec["src"], "pk": spec["pk"]}
            # ---- 增量：store 文件没变 + 库内行数没变 → 跳过（`--force` 强制重灌）----
            try:
                mtime, _ = _store_stat(src, table, spec)
            except Exception:                                    # noqa: BLE001
                mtime = None
            cur_rows = _count(con, table)
            if mtime is not None and not force:
                prev = _unchanged(con, table, mtime, cur_rows)
                if prev:
                    rec.update(status="unchanged", rows_after=cur_rows)
                    rec.update({k: v for k, v in prev.items() if k != "rows_after"})
                    out["tables"][table] = rec
                    print(f"[skip] {table:24s} store 未变（{cur_rows:,} 行，"
                          f"上次同步 {prev.get('synced_at')}）→ 跳过")
                    continue
            try:
                df = src.read(spec["src"])
            except AxDataSourceError as e:
                rec.update(status="missing_store", error=str(e).splitlines()[0])
                out["tables"][table] = rec
                print(f"[skip] {table}: store 缺失（{rec['error']}）")
                continue
            extra = _assert_columns(table, spec, df)
            if extra:
                rec["undeclared_cols"] = extra
                print(f"[warn] {table}: parquet 里有 {len(extra)} 个未落库的业务列（如实报出，不静默丢）："
                      f"{extra[:6]}")
            rows, skipped = [], 0
            for r in df.to_dict("records"):
                t = _norm(r, spec)
                if t is None:
                    skipped += 1
                else:
                    rows.append(t)
            if skipped:
                print(f"[warn] {table}: {skipped} 行因主键列为空被跳过（NULL 在 PK 里不去重）")
            _assert_pk_unique(table, spec, rows)
            before, written, new = _upsert(con, table, spec, rows, dry)
            after = before + new if not dry else before
            if not dry and mtime is not None:
                _mark_synced(con, table, mtime, len(df), after)
            rec.update(status="ok", store_rows=int(len(df)), kept=len(rows), skipped=skipped,
                       rows_before=before, rows_written=written, rows_new=new, rows_after=after)
            out["tables"][table] = rec
            print(f"[ok] {table:24s} store={len(df):>7,} → 入库 {len(rows):>7,} 行 "
                  f"（{before:,} → {after:,}，新增 {new:,}，跳过 {skipped}）")
        if not dry:
            out["stats"] = stats(con)
    finally:
        con.close()
    return out


def stats(con: sqlite3.Connection | None = None) -> dict:
    own = con is None
    if own:
        con = sqlite3.connect(str(DB))
    res = {}
    try:
        for table, spec in SPECS.items():
            try:
                n = int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            except sqlite3.OperationalError:
                res[table] = {"rows": 0, "exists": False}
                continue
            d = {"rows": n, "exists": True, "pk": spec["pk"]}
            for c in spec["cols"]:
                if c in DATE_COLS:
                    lo, hi = con.execute(
                        f'SELECT MIN("{c}"), MAX("{c}") FROM "{table}"').fetchone()
                    d["date_col"] = c
                    d["date_range"] = [lo, hi]
                    break
            res[table] = d
    finally:
        if own:
            con.close()
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AxData（第十三批）store parquet → cninfo_market.db")
    ap.add_argument("--stats", action="store_true", help="只看库内现状（不读 store、不写库）")
    ap.add_argument("--from-store", action="store_true", help="从 store parquet 灌库（默认行为）")
    ap.add_argument("--only", default="", help="只处理这些表（逗号分隔）")
    ap.add_argument("--dry-run", action="store_true", help="只校验（含 PK 唯一性）不写库")
    ap.add_argument("--force", action="store_true",
                    help="忽略「store 未变则跳过」的增量判断，强制重灌（用于修库/换口径）")
    ap.add_argument("--store", default="", help="覆盖 store 根目录")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    if args.stats:
        s = stats()
        if args.json:
            print(json.dumps(s, ensure_ascii=False, indent=1))
        else:
            print(f"库：{DB}")
            for t, d in s.items():
                rng = d.get("date_range") or []
                print(f"  {t:24s} {d['rows']:>8,} 行  {d.get('date_col',''):>16s} "
                      f"{(rng[0] if rng else '')}~{(rng[1] if rng else '')}")
        return 0

    only = [x.strip() for x in args.only.split(",") if x.strip()]
    bad = [t for t in only if t not in SPECS]
    if bad:
        print(f"未知表：{bad}；可用 {sorted(SPECS)}")
        return 2
    res = sync(only=only or None, dry=args.dry_run, store=args.store or None, force=args.force)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    ok = sum(1 for t in res["tables"].values() if t.get("status") == "ok")
    skip_unchanged = sum(1 for t in res["tables"].values() if t.get("status") == "unchanged")
    miss = sum(1 for t in res["tables"].values() if t.get("status") == "missing_store")
    print(f"\n完成：{ok} 表入库（重灌）/ {skip_unchanged} 表 store 未变跳过 / "
          f"{miss} 表 store 缺失 / 共 {len(res['tables'])} 表"
          + ("（dry-run，未写库）" if args.dry_run else "")
          + ("（--force：忽略增量跳过）" if args.force else ""))
    return 0 if not miss else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())

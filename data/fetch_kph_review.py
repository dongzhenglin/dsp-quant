# -*- coding: utf-8 -*-
"""data/fetch_kph_review.py — 开盘红（kaipanhong.com）口径落库 ★2026-10-04 新增（第十二批）

为什么需要它（这一批**唯一能补 DSHQuant 既有缺口**的通道）
==========================================================
`data/cache/limit_pool.db` 现有的池**全部受滚动窗口限制、都不能按日期区间回补**：
`pool_rows`（东财 push2ex）起点 20260827、`pool_rows_hithink` 的 dt/zb 最早 2025-09-19、
`pool_rows_tdx`（通达信 F10）是本批前唯一可回补的通道（起点 20260803）。

**开盘红的历史端点全部是"日期寻址"的**（`Day` / `Date` 参数）⇒ 可把上面这些洞继续往前填，
而且它给的是**别处没有的三样东西**：
  ① **风向标**（26 只/日，含涨跌幅）—— 东财/同花顺/通达信三家都没有这个名单；
  ② **10 档涨跌分布**（rise_1..10 / fall_-1..-10）+ 两市成交额 —— 市场宽度(breadth)因子的直接原料，
     全库此前**没有任何涨跌分布表**；
  ③ **涨停原因长文**（`reason_detail` 数百字）+ **板块事件流**（大单一字/直线拉升/人气股杀跌…）。

★它走"数据源软件"的适配器，不自己写协议（本仓铁律：取数在数据源软件、DSHQuant 只做落库）
=========================================================================================
    <数据源软件>\\数据源软件.cmd fetch sentiment       --date 2026-09-01 --date-end 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch sentiment_ladder --date 2026-09-01 --date-end 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch market_flow      --date 2026-09-01 --date-end 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch limit_review     --date 2026-09-01 --date-end 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch sector_rank      --date 2026-09-01 --date-end 2026-09-30
落盘：`<数据源软件>\\store\\{sentiment,sentiment_ladder,market_flow,limit_review,sector_rank}\\levistock_kph_*.parquet`
本脚本**只读那些 parquet → 写 DSHQuant 的库**（可离线重跑；parquet 在就能重灌）。

★落表（`data/cache/sentiment_ext.db`，新库、新表，**绝不与既有池混表**）
=====================================================================
| 表 | 源 parquet | PK | 说明 |
|---|---|---|---|
| `market_breadth_kph` | sentiment/levistock_kph_emotion | `(as_of)` | 10 档涨跌分布 + 涨跌停家数 + 两市成交额 |
| `pool_rows_kph` | sentiment/levistock_kph_{zt,dt,wind} | `(as_of, pool_type, code)` | `pool_type ∈ zt/dt/**wind**`（wind=风向标，★独有） |
| `ladder_kph` | sentiment_ladder/levistock_kph_ladder | `(as_of, code)` | 涨停天梯（板块×连板×一字/人气） |
| `market_flow_kph` | market_flow/levistock_kph_pmsl | `(as_of, row_key)` | 板块事件流（`row_key`=业务字段 sha1，上游无自然键） |
| `limit_review_kph` | limit_review/levistock_kph_review | `(as_of, plate_code, code)` | 板块×涨停股×原因长文 |
| `sector_rank_kph` | sector_rank/levistock_kph_rank | `(as_of, zs_type, plate_id)` | 精选/行业/地区三套板块排行 |
| `sector_member_kph` | sector_rank/levistock_kph_members | `(as_of, plate_id, code)` | 历史板块成分股（需在 sources.yaml 开 `levistock_kph_members_top`） |

★口径纪律（实测，别记错）
==========================
· **落列只认"实测核对过"的字段**：数据源软件侧适配器已按实测重建映射（上游 SDK 的字段表有 4 处与实测不符，
  见 `数据源软件/docs/22_levistock整合_20261004.md`）；本脚本**不再改名、不再换算**，原样落库。
· **`f4` / `f29` 不是语义列**：`f4` 仅在**风向标**行是涨跌幅（涨停/跌停行恒 0）；
  `f29` 实测**恒等于** `turnover_rate`（上游 SDK 文档把它当 `change_pct` 是错的）⇒ 消费方别用。
· **`as_of` 用上游回显的交易日**（不是系统日期）：上游"今天实时"端点在休市日会回显上一交易日。
· **禁 `fillna(0)`**：上游 `errcode=1020`（非交易日）由适配器判成 empty，不会产生 0 行假数据；
  但别把库里的 NULL 当成 0。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_kph_review.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_kph_review.py --from-store     # 只灌 parquet 已有日期
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_kph_review.py --date 2026-09-01 --date-end 2026-09-30
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_kph_review.py --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # D:\\DEEPSEEK\\DSHQuant
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "data" / "cache" / "sentiment_ext.db"
# ★R45：同级目录兜底（原硬编码搬家前的旧根）
SOURCE_ROOT = Path(os.environ.get("DSQ_SOURCE_ROOT") or (BASE.parent / "数据源软件"))
STORE = SOURCE_ROOT / "store"
SOURCE = "levistock_kph"

# ★★**执行顺序：本脚本是"消费型写入器"，必须排在适配器之后 —— 已由 runner 根治**
#   （2026-10-04 第十二批。此前是**实测缺陷**，此处留档以免重蹈）
#   `数据源软件/core/runner.py::build_plan` 旧语义对每个域固定为
#       writers（DSHQuant 脚本）→ adapter_chain（数据源软件适配器），
#   且"**第一个成功的步骤就结束该域**"（`domain_ok = True; break`）
#   ⇒ 本脚本（读 store parquet 落库）一旦成功，**同位真正取数的适配器永远不会执行**
#     —— 实测 `datasource update --only market_flow` 计划 2 步只跑 1 步、**store mtime 未变**
#     （"能力被自己的消费脚本饿死"，与 `auction` 域"3 只测试票假绿"同类）。
#   ★**根治**：本域在 `config/sources.yaml` 声明 **`writer_order: after_adapter`** ⇒ 计划变为
#     `adapter_chain → writers(post)`，且 post 步骤**全部都要跑**，域状态在末尾统一裁决
#     （取数 ok + 落库 ok → ok；只有一边 → degraded）。
#   ⇒ 因此本脚本**不再自己取数**（初版曾用"调数据源软件 CLI 单源探针"打补丁，已随根治删除）：
#     取数归适配器、落库归本脚本，各就各位。离线重灌直接用 `--from-store`。


# 表 → (store 相对路径, PK, 落库列)
# ★列顺序即建表顺序；PK 里的列必须在列集合里
TABLES: dict[str, dict] = {
    "market_breadth_kph": {
        "path": "sentiment/levistock_kph_emotion.parquet",
        "pk": ["as_of"],
        "cols": ["as_of", "zt", "dt", "sjzt", "sjdt", "stzt", "stdt", "rise_num", "fall_num",
                 "flat_num", "sign", "szln", "qscln", "s_zrcs", "q_zrcs", "zs_zdfb",
                 *[f"rise_{i}" for i in range(1, 11)], *[f"fall_{i}" for i in range(1, 11)]],
    },
    "pool_rows_kph": {
        "path": None,                                   # 三个文件合并
        "paths": ["sentiment/levistock_kph_zt.parquet", "sentiment/levistock_kph_dt.parquet",
                  "sentiment/levistock_kph_wind.parquet"],
        "pk": ["as_of", "pool_type", "code"],
        "cols": ["as_of", "pool_type", "code", "name", "limit_time", "open_time", "seal_amount",
                 "limit_tag", "limit_count", "themes", "net_inflow", "turnover", "turnover_rate",
                 "market_cap", "reason", "seal_money", "industry_id", "industry_zt", "f4", "f29"],
    },
    "ladder_kph": {
        "path": "sentiment_ladder/levistock_kph_ladder.parquet",
        "pk": ["as_of", "code"],
        "cols": ["as_of", "code", "name", "board_count", "limit_time", "plate_code", "plate_name",
                 "is_big_single", "is_popular", "plate_limit_up_count", "stock_amount",
                 "plate_amount"],
    },
    "market_flow_kph": {
        "path": "market_flow/levistock_kph_pmsl.parquet",
        "pk": ["as_of", "row_key"],
        "row_key_cols": ["date", "ts", "tag_id", "plate_code", "detail"],
        "cols": ["as_of", "row_key", "event_time", "ts", "tag_id", "tag_name", "tag_attr",
                 "plate_code", "plate_name", "detail", "stock_count", "stocks", "stock_names"],
    },
    "limit_review_kph": {
        "path": "limit_review/levistock_kph_review.parquet",
        "pk": ["as_of", "plate_code", "code"],
        "cols": ["as_of", "plate_code", "plate_name", "code", "name", "board_text",
                 "board_count", "concept", "reason", "reason_detail"],
    },
    "sector_rank_kph": {
        "path": "sector_rank/levistock_kph_rank.parquet",
        "pk": ["as_of", "zs_type", "plate_id"],
        "cols": ["as_of", "zs_type", "zs_code", "plate_id", "plate_name", "member_count",
                 "change_pct", "amplitude", "amount", "net_inflow", "buy_amount", "sell_amount",
                 "turnover_rate", "market_cap", "avg_change", "f12", "f13", "f14", "f15", "f16",
                 "f17", "f18"],
    },
    "sector_member_kph": {
        "path": "sector_rank/levistock_kph_members.parquet",
        "pk": ["as_of", "plate_id", "code"],
        "cols": ["as_of", "zs_type", "plate_id", "plate_name", "code", "name", "tags", "price",
                 "change_pct", "amount", "turnover_rate", "float_amount", "main_buy", "main_sell",
                 "main_net", "buy_ratio", "sell_ratio", "net_ratio", "limit_tag", "rank_tag",
                 "f33", "f40", "f60", "f61", "f62"],
    },
}

# 落库里额外的溯源列（不进 PK）
EXTRA = ("source", "updated_at")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _txt(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v != v:                      # NaN
        return None
    s = str(v).strip()
    return s or None


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _int(v):
    f = _num(v)
    return None if f is None else int(f)


def _iso(v) -> str:
    s = (_txt(v) or "")[:10]
    return s if len(s) == 10 else ""


_TEXT_COLS = ("as_of", "date", "code", "row_key", "name", "limit_time", "open_time",
              "limit_tag", "themes", "reason", "seal_money", "industry_id", "plate_code",
              "plate_name", "event_time", "tag_name", "detail", "stocks", "stock_names",
              "board_text", "concept", "reason_detail", "zs_type", "zs_code", "plate_id",
              "tags", "rank_tag", "sign", "zs_zdfb", "source", "updated_at", "pool_type")


def _ensure_schema(con: sqlite3.Connection) -> None:
    for table, spec in TABLES.items():
        cols = list(spec["cols"]) + [c for c in EXTRA if c not in spec["cols"]]
        defs = []
        for c in cols:
            typ = "REAL"
            if c in _TEXT_COLS:
                typ = "TEXT"
            if c in spec["pk"] and c != "as_of":
                typ = "TEXT NOT NULL"
            if c == "as_of":
                typ = "TEXT NOT NULL"
            if c == "row_key":
                typ = "TEXT NOT NULL"
            defs.append(f'"{c}" {typ}')
        pk = ", ".join(f'"{c}"' for c in spec["pk"])
        con.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(defs)}, PRIMARY KEY ({pk}))')
    con.commit()


def _load(path: Path, spec: dict, keyrow: str = "") -> list[dict]:
    import pandas as pd
    df = pd.read_parquet(path)
    col_map = {"date": "as_of"}
    if spec.get("row_key_cols"):
        pass
    out = []
    for rec in df.to_dict("records"):
        d = dict(rec)
        for a, b in col_map.items():
            if a in d and b not in d:
                d[b] = d[a]
        if spec.get("row_key_cols"):
            raw = json.dumps([d.get(c) for c in spec["row_key_cols"]], ensure_ascii=False,
                             default=str)
            d["row_key"] = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]
        if "limit_time" in d:
            d["event_time"] = None
        out.append(d)
    return out


def _norm(rec: dict, spec: dict, pool_type: str = "") -> tuple | None:
    vals = []
    for c in spec["cols"]:
        v = rec.get(c)
        if c == "as_of":
            v = _iso(v) or ""
            if not v:
                return None
        elif c in ("pool_type",) and pool_type:
            v = pool_type
        elif c in ("code", "plate_id", "plate_code", "zs_type", "row_key", "event_time",
                   "limit_time", "open_time", "limit_tag", "themes", "reason", "seal_money",
                   "industry_id", "plate_name", "tag_name", "detail", "stocks", "stock_names",
                   "board_text", "concept", "reason_detail", "zs_code", "tags", "rank_tag",
                   "sign", "zs_zdfb", "name"):
            v = _txt(v)
        elif c in ("ts", "tag_id", "tag_attr", "stock_count", "board_count", "limit_count",
                   "is_big_single", "is_popular", "plate_limit_up_count", "industry_zt",
                   "member_count", "f4", "f29", "f12", "f13", "f14", "f15", "f16", "f17", "f18",
                   "f33", "f40", "f60", "f61", "f62"):
            v = _int(v)
        else:
            v = _num(v)
        vals.append(v)
    return tuple(vals)


def _upsert(con: sqlite3.Connection, table: str, spec: dict, rows: list, dry: bool) -> tuple:
    if not rows:
        return (0, 0)
    def _n() -> int:
        try:
            return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        except sqlite3.OperationalError:
            return 0
    if dry:
        return (len(rows), 0)
    cols = list(spec["cols"]) + [c for c in EXTRA if c not in spec["cols"]]
    payload = [r + (SOURCE, _now()) for r in rows]
    ph = ",".join("?" * len(cols))
    before = _n()
    con.executemany(f'INSERT OR REPLACE INTO "{table}" ({",".join(chr(34)+c+chr(34) for c in cols)}) '
                    f"VALUES ({ph})", payload)
    con.commit()
    return (len(payload), _n() - before)


def sync(con: sqlite3.Connection, start: str, end: str, dry: bool) -> dict:
    detail, total, new_total = {}, 0, 0
    for table, spec in TABLES.items():
        paths = spec.get("paths") or []
        entries: list[tuple[Path, str]] = []
        if spec.get("path"):
            entries = [(STORE / spec["path"], "")]
        else:
            for p in paths:
                pt = Path(p).stem.replace("levistock_kph_", "")
                entries.append((STORE / p, pt))
        rows, missing, skipped = [], [], 0
        for fp, pool_type in entries:
            if not fp.exists():
                missing.append(str(fp.relative_to(STORE)) if STORE in fp.parents else str(fp))
                continue
            for rec in _load(fp, spec):
                d = rec.get("as_of") or rec.get("date")
                ds = _iso(d)
                if not ds:
                    skipped += 1
                    continue
                # ★★2026-10-04 修复（HIGH·静默无产出的"假成功"）★★
                #   原实现：`ds` 是 ISO（'2026-08-03'），而 `start/end` 来自 CLI 且被
                #   `.replace("-","")[:8]` 压成紧凑式（'20260801'）⇒ 字符串比较里
                #   `'-'`(0x2D) < `'0'`(0x30)，于是 **'2026-08-03' < '20260801' 恒为真**，
                #   **带 --date/--date-end 的每一次调用都会把全部行当"早于起点"跳过**，
                #   却仍然 exit 0 并打印"处理 0 行 跳过 N"——正是 AGENTS.md 警告的
                #   "静默无产出被记成功"类缺陷（实测：limit_review 回补 2026-08 时 1,649 行全部被跳）。
                #   修法：比较前把 ds 归一成与 start/end **同一形态**（紧凑 YYYYMMDD）。
                dsc = ds.replace("-", "")
                if start and dsc < start:
                    skipped += 1
                    continue
                if end and dsc > end:
                    skipped += 1
                    continue
                r = _norm(rec, spec, pool_type)
                if r is None:
                    skipped += 1
                    continue
                rows.append(r)
        n, new = _upsert(con, table, spec, rows, dry)
        total += n
        new_total += new
        detail[table] = {"rows": n, "new": new, "skipped": skipped, "missing": missing}
    return {"detail": detail, "rows": total, "new": new_total}


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}（先跑一次本脚本或 --from-store）")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        print(f"库   : {DB}")
        for table in TABLES:
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            except sqlite3.OperationalError:
                print(f"  {table:22s} （无此表）")
                continue
            rng = con.execute(f'SELECT MIN(as_of), MAX(as_of), COUNT(DISTINCT as_of) '
                              f'FROM "{table}"').fetchone()
            print(f"  {table:22s} {n:>7,} 行  {rng[0]} ~ {rng[1]}  ({rng[2]} 个交易日)")
        try:
            print("  --- pool_rows_kph 按池 ---")
            for r in con.execute("SELECT pool_type, COUNT(*), MIN(as_of), MAX(as_of) "
                                 "FROM pool_rows_kph GROUP BY pool_type ORDER BY pool_type"):
                print(f"      {r[0]:5s} {r[1]:>6,} 行  {r[2]} ~ {r[3]}")
        except sqlite3.OperationalError:
            pass
        try:
            print("  --- market_breadth_kph 最近 5 个交易日 ---")
            for r in con.execute("SELECT as_of, zt, dt, rise_num, fall_num, qscln FROM market_breadth_kph "
                                 "ORDER BY as_of DESC LIMIT 5"):
                print(f"      {r[0]}  ZT={r[1]} DT={r[2]} 涨={r[3]} 跌={r[4]} 成交额={r[5]}")
        except sqlite3.OperationalError:
            pass
        for table, col in (("limit_review_kph", "reason_detail"), ("market_flow_kph", "detail")):
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{col}" IS NOT NULL').fetchone()[0]
                print(f"  {table}.{col} 非空 {n:,} 行")
            except sqlite3.OperationalError:
                pass
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="开盘红口径（情绪/打板/天梯/事件流/涨停复盘/板块排行）→ sentiment_ext.db")
    ap.add_argument("--stats", action="store_true", help="只打统计")
    ap.add_argument("--from-store", action="store_true", help="只灌 store parquet 里已有的全部日期")
    ap.add_argument("--date", default="", help="起始日 YYYY-MM-DD（过滤 store 行）")
    ap.add_argument("--date-end", default="", help="截止日 YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写库")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0
    if not STORE.exists():
        print(f"[FAIL] 找不到数据源软件 store：{STORE}")
        return 2
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    try:
        _ensure_schema(con)
        start = (args.date or "").replace("-", "")[:8]
        end = (args.date_end or "").replace("-", "")[:8] or start
        res = sync(con, start, end, args.dry_run)
        for table, d in res["detail"].items():
            miss = f"  缺文件 {d['missing']}" if d["missing"] else ""
            print(f"  {table:22s} 处理 {d['rows']:>6,} 行  净新增 {d['new']:>6,}  "
                  f"跳过 {d['skipped']:>4}  {miss}")
        print(f"[结果] rows={res['rows']} new={res['new']} "
              f"range={start or 'ALL'}~{end or 'ALL'} db={DB.name}"
              + ("（dry-run，未写库）" if args.dry_run else ""))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

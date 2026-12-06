# -*- coding: utf-8 -*-
"""data/fetch_cls_market.py — 财联社（cls.cn）行情侧落库 ★2026-10-04 新增（第十二批）

为什么需要它
============
DSHQuant 此前**只有财联社的电报快讯**（走 `data/fetch_astock_skill.py` 的 `cls_telegraph`，滚动 N 页），
**没有财联社的情绪/风口/主线/板块热度/轮动**。这一批补上，且其中**电报升级为"按日回补"**：

| 数据 | 性质 | 本仓此前 |
|---|---|---|
| 市场情绪（market_degree 0-100 / 封板率 / 高开率 / 获利率 / 10 档涨跌分布 / 连板梯队） | 当日快照 | 零覆盖（`sentiment` 域是开盘啦口径） |
| 涨停池（**含涨停原因长文** + 所属板块 + 涨停时间） | 当日快照 | 只有同花顺短标签 `limit_up_reason` |
| 风口板块 + 催化剂原文 / 主线机会 / 风格 / 风口 | 当日快照 | **零覆盖**（叙事文本，不是数字） |
| 板块热度值 + 排名变化 / 板块轮动（每日 top10） | 当日快照 / 4 或 30 日窗口 | **零覆盖** |
| 电报快讯（**按指定历史日期取全当日**） | **可按日回补** | 只有"最近 N 页"滚动抓取 |

★它走"数据源软件"的适配器，不自己写协议（本仓铁律：取数在数据源软件、DSHQuant 只做落库）
=========================================================================================
    <数据源软件>\\数据源软件.cmd fetch sentiment    --date 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch market_wind  --date 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch sector_heat  --date 2026-09-30
    <数据源软件>\\数据源软件.cmd fetch news_flash   --date 2026-09-01 --date-end 2026-09-30
落盘：`<数据源软件>\\store\\{sentiment,market_wind,sector_heat,news_flash}\\levistock_cls_*.parquet`
本脚本**只读那些 parquet → 写 DSHQuant 的库**（可离线重跑）。

★落表（`data/cache/sentiment_ext.db`，与 `fetch_kph_review.py` 共库、**分表**）
============================================================================
| 表 | 源 parquet | PK |
|---|---|---|
| `emotion_cls` | sentiment/levistock_cls_emotion | `(as_of)` |
| `zt_pool_cls` | sentiment/levistock_cls_zt | `(as_of, secu_code)` |
| `wind_cls` | market_wind/levistock_cls_tuyere | `(as_of, plate_code)` |
| `wind_stocks_cls` | market_wind/levistock_cls_tuyere_stocks | `(as_of, plate_code, secu_code)` |
| `mainline_cls` | market_wind/levistock_cls_mainline | `(as_of, kind, id)` |
| `sector_heat_cls` | sector_heat/levistock_cls_heat | `(as_of, plate_code)` |
| `sector_rotation_cls` | sector_heat/levistock_cls_rotation | `(as_of, trade_date, plate_code)` |
| `telegraph_cls` | news_flash/levistock_cls_telegraph | `(id)` ★**可按日回补** |

★口径与边界（实测）
==================
· **前 7 张表都是"当日快照"**（上游无日期参数）⇒ **漏一天即永久缺口**、不可回补；
  `as_of` 由数据源软件侧按**交易日历派生的最近已收盘交易日**写入（不是系统日期）。
  ⚠️因此"库里 as_of=2026-09-30"不代表"那天抓的"——长假里抓的也是同一个 as_of（会覆盖同日行，属预期）。
· **`telegraph_cls` 例外**：上游用 `last_time` 时间戳向前翻页 ⇒ **能按指定历史日期取全当日**，
  且适配器按 `ctime` 落当日 + 按 `id` 去重（实测 2026-09-30 red = 50 条 / 3 页）。
· **`shsz_balance` / `preview_balance` / `*_change_px` 是上游的格式化字符串**（`"1.44万亿"` / `"+288亿"`），
  **原样存 TEXT**：解析成数字要自己定义"万亿/亿"的进位规则，本脚本**不猜**（要精确值请用
  `market_breadth_kph.qscln`＝开盘红口径，★单位**万元**）。
· `emotion_cls.limit_up_board_json` 是连板梯队 `{层级: {count, continuous_rate}}` 原样 JSON。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_cls_market.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_cls_market.py --from-store
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_cls_market.py --date 2026-09-01 --date-end 2026-09-30
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_cls_market.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "data" / "cache" / "sentiment_ext.db"
STORE = Path(os.environ.get("DSQ_SOURCE_ROOT") or (BASE.parent / "数据源软件")) / "store"
SOURCE = "levistock_cls"

# ★★**执行顺序：本脚本是"消费型写入器"，必须排在适配器之后 —— 已由 runner 根治**
#   （2026-10-04 第十二批；与 `data/fetch_kph_review.py` 同因同解，缺陷留档见该文件头注释）
#   本域在 `config/sources.yaml` 声明 **`writer_order: after_adapter`** ⇒ 计划为
#   `adapter_chain → writers(post)`，post 步骤全部都要跑、末尾统一裁决。
#   ⇒ 本脚本**不再自己取数**（初版"调 CLI 单源探针"的补丁已随根治删除）；离线重灌用 `--from-store`。


TEXT_COLS = ("as_of", "secu_code", "name", "plate_code", "plate_name", "catalyst", "kind",
             "desc", "plates", "faucets_json", "trade_date", "time", "title", "brief", "content",
             "level", "category", "shsz_balance", "shsz_balance_change_px", "preview_balance",
             "preview_balance_change_px", "up_ratio", "performance", "up_open_ratio",
             "profit_ratio", "limit_up_board_json", "up_reason", "plate_names", "source",
             "updated_at")

# 表 → (store 相对路径, 日期列, PK, 列)
TABLES: dict[str, dict] = {
    "emotion_cls": {
        "path": "sentiment/levistock_cls_emotion.parquet", "date": "as_of", "pk": ["as_of"],
        "cols": ["as_of", "market_degree", "shsz_balance", "shsz_balance_change_px",
                 "preview_balance", "preview_balance_change_px", "up_ratio", "up_ratio_num",
                 "up_open_num", "performance", "up_open_ratio", "profit_ratio", "rise_num",
                 "fall_num", "flat_num", "up_num", "down_num", "suspend_num",
                 "up_2", "up_4", "up_6", "up_8", "up_10",
                 "down_2", "down_4", "down_6", "down_8", "down_10", "limit_up_board_json"],
    },
    "zt_pool_cls": {
        "path": "sentiment/levistock_cls_zt.parquet", "date": "as_of",
        "pk": ["as_of", "secu_code"],
        "cols": ["as_of", "secu_code", "name", "last_px", "change", "time", "up_reason",
                 "num_stocks", "plate_names"],
    },
    "wind_cls": {
        "path": "market_wind/levistock_cls_tuyere.parquet", "date": "as_of",
        "pk": ["as_of", "plate_code"],
        "cols": ["as_of", "plate_code", "plate_name", "catalyst", "subject_id"],
    },
    "wind_stocks_cls": {
        "path": "market_wind/levistock_cls_tuyere_stocks.parquet", "date": "as_of",
        "pk": ["as_of", "plate_code", "secu_code"],
        "cols": ["as_of", "plate_code", "plate_name", "secu_code", "secu_name", "last_px",
                 "change", "limit_up_days"],
    },
    "mainline_cls": {
        "path": "market_wind/levistock_cls_mainline.parquet", "date": "as_of",
        "pk": ["as_of", "kind", "id"],
        "cols": ["as_of", "kind", "id", "continued", "hot", "desc", "plates", "faucets_json"],
    },
    "sector_heat_cls": {
        "path": "sector_heat/levistock_cls_heat.parquet", "date": "as_of",
        "pk": ["as_of", "plate_code"],
        "cols": ["as_of", "plate_code", "plate_name", "rank", "cur_heat", "rank_change", "is_new"],
    },
    "sector_rotation_cls": {
        "path": "sector_heat/levistock_cls_rotation.parquet", "date": "as_of",
        "pk": ["as_of", "trade_date", "plate_code"],
        "cols": ["as_of", "trade_date", "rank", "plate_code", "plate_name", "change_pct"],
    },
    "telegraph_cls": {
        "path": "news_flash/levistock_cls_telegraph.parquet", "date": "date", "pk": ["id"],
        # ★PK 用上游 id（不是 as_of）：这样**同一条电报只存一份**，且可按日回补多天而不重复
        "cols": ["as_of", "id", "time", "ctime", "title", "brief", "content", "level", "category",
                 "reading_num", "plates"],
    },
}
EXTRA = ("source", "updated_at")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _txt(v):
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _iso(v) -> str:
    s = (_txt(v) or "")[:10]
    return s if len(s) == 10 else ""


def _ensure_schema(con: sqlite3.Connection) -> None:
    for table, spec in TABLES.items():
        cols = list(spec["cols"]) + [c for c in EXTRA if c not in spec["cols"]]
        defs = []
        for c in cols:
            typ = "TEXT" if c in TEXT_COLS else "REAL"
            if c in spec["pk"]:
                typ = "TEXT NOT NULL"
            defs.append(f'"{c}" {typ}')
        pk = ", ".join(f'"{c}"' for c in spec["pk"])
        con.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(defs)}, PRIMARY KEY ({pk}))')
    con.commit()


def _secu(code):
    """写入侧代码归一：任意写法 → 后缀式（★Q1：入库即标准写法，避免 `sz920061` 类脏码）。

    ★空值必须保持 **None**（而不是 ""）：PK 空值闸门判的是 `is None`，
      返回空串会让「真 PK 列为空」的行**漏过闸门**（test_downloader_fixes_B B4 抓的就是这条）。
    """
    from data.code_norm import to_suffix   # ★单一事实来源（Q1）
    if code in (None, ""):
        return None
    v = to_suffix(code)
    return v if v else None


def _rows_for(spec: dict, path: Path, start: str, end: str) -> tuple:
    import pandas as pd
    df = pd.read_parquet(path)
    rows, skipped = [], 0
    dcol = spec["date"]
    for rec in df.to_dict("records"):
        ds = _iso(rec.get(dcol) if dcol in rec else rec.get("as_of") or rec.get("date"))
        if not ds:
            skipped += 1
            continue
        # ★★2026-10-04 修复（HIGH·与 fetch_kph_review.py 同源的"假成功"）★★
        #   `ds` 是 ISO（'2026-08-03'），`start/end` 由 CLI 压成紧凑式（'20260801'）
        #   ⇒ `'-'` < `'0'` 使 `ds < start` 恒真 ⇒ **带 --date 的调用把全部行跳过却 exit 0**。
        #   修法：比较前把 ds 归一成紧凑 YYYYMMDD（与 start/end 同形态）。
        dsc = ds.replace("-", "")
        if (start and dsc < start) or (end and dsc > end):
            skipped += 1
            continue
        vals = []
        for c in spec["cols"]:
            if c == "as_of":
                vals.append(ds)
            elif c == "secu_code":
                vals.append(_secu(rec.get(c)))          # ★Q1：入库即归一
            elif c in TEXT_COLS:
                vals.append(_txt(rec.get(c)))
            else:
                vals.append(_num(rec.get(c)))
        # ★★2026-10-04 B4 修复（MEDIUM·PK 纪律）★
        #   原文（旧 :201）：`if any(v is None for v in vals[:len(spec["pk"])])`
        #     —— 用**位置切片**假设"PK 列就是 cols 的前 N 列"，但本文件里两处 cols 顺序 ≠ pk 顺序：
        #       · `sector_rotation_cls`（`:130`）pk=[as_of,trade_date,plate_code] 而
        #         cols=[as_of,trade_date,**rank**,plate_code,plate_name,change_pct] → 实际检查的是
        #         (as_of, trade_date, **rank**)；
        #       · `wind_stocks_cls`（`:114`）pk=[as_of,plate_code,secu_code] 而
        #         cols=[as_of,plate_code,**plate_name**,secu_code,...] → 实际检查的是
        #         (as_of, plate_code, **plate_name**)。
        #   两种后果（dshquant_downloaders.md MEDIUM-8）：
        #     ① rank / plate_name 为空时**合法行被静默丢弃**（只进 skipped 计数、退出码 0）；
        #     ② 真正的 PK 列 plate_code / secu_code 为空时**闸门放行** → 撞 `_ensure_schema()`
        #        给 PK 列写的 `TEXT NOT NULL`（`:172-173`）→ sqlite3.IntegrityError 冒出 sync()，
        #        该次运行在遍历到这张表时中断，字典序在它之后的表当次完全没有同步。
        #   正确写法照同仓对照组 `data/fetch_hsgt_flow.py:196-198`（**按列名**取 PK 值判空）：
        #     该处 `bad = {c: int(df[c].isna().sum()) for c in PK if ...}` → 按名而不是按位。
        #   实测现状（`_probe_cls.py`）：两张表 as_of/trade_date/plate_code/rank/plate_name/secu_code
        #     的 null 全为 0，所以**今天不炸**，本项是消除潜伏缺陷。
        _ci = {c: i for i, c in enumerate(spec["cols"])}
        _bad_pk = [c for c in spec["pk"] if vals[_ci[c]] is None]
        if _bad_pk:
            skipped += 1
            continue
        rows.append(tuple(vals))
    return rows, skipped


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
    quoted = ",".join(f'"{c}"' for c in cols)
    before = _n()
    con.executemany(f'INSERT OR REPLACE INTO "{table}" ({quoted}) VALUES ({ph})', payload)
    con.commit()
    return (len(payload), _n() - before)


def sync(con: sqlite3.Connection, start: str, end: str, dry: bool) -> dict:
    detail, total, new_total = {}, 0, 0
    for table, spec in TABLES.items():
        fp = STORE / spec["path"]
        if not fp.exists():
            detail[table] = {"rows": 0, "new": 0, "skipped": 0, "missing": spec["path"]}
            continue
        rows, skipped = _rows_for(spec, fp, start, end)
        n, new = _upsert(con, table, spec, rows, dry)
        total += n
        new_total += new
        detail[table] = {"rows": n, "new": new, "skipped": skipped, "missing": ""}
    return {"detail": detail, "rows": total, "new": new_total}


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        print(f"库   : {DB}")
        for table in TABLES:
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            except sqlite3.OperationalError:
                print(f"  {table:20s} （无此表）")
                continue
            dc = "as_of" if table != "telegraph_cls" else "as_of"
            rng = con.execute(f'SELECT MIN({dc}), MAX({dc}), COUNT(DISTINCT {dc}) '
                              f'FROM "{table}"').fetchone()
            print(f"  {table:20s} {n:>7,} 行  {rng[0]} ~ {rng[1]}  ({rng[2]} 个交易日)")
        for table, col in (("zt_pool_cls", "up_reason"), ("wind_cls", "catalyst"),
                           ("mainline_cls", "faucets_json"), ("telegraph_cls", "content")):
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{col}" IS NOT NULL').fetchone()[0]
                print(f"  {table}.{col} 非空 {n:,} 行")
            except sqlite3.OperationalError:
                pass
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="财联社行情侧（情绪/涨停池/风口/主线/热度/轮动/电报）→ sentiment_ext.db")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--from-store", action="store_true")
    ap.add_argument("--date", default="")
    ap.add_argument("--date-end", default="")
    ap.add_argument("--dry-run", action="store_true")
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
            print(f"  {table:20s} 处理 {d['rows']:>6,} 行  净新增 {d['new']:>6,}  "
                  f"跳过 {d['skipped']:>4}  {miss}")
        print(f"[结果] rows={res['rows']} new={res['new']} range={start or 'ALL'}~{end or 'ALL'} "
              f"db={DB.name}" + ("（dry-run，未写库）" if args.dry_run else ""))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

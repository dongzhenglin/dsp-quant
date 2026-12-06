# -*- coding: utf-8 -*-
"""data/fetch_lhb_seat.py — 龙虎榜「席位级」三表落库（capitalfarmer 能力清单，2026-10-04 新增）

背景（为什么这是个真缺口）
-------------------------
DSHQuant 既有龙虎榜只有**个股汇总**：`data/cache/lhb_full.db::lhb_detail`
（PK `(date, code)`）。它答不了三类问题：
① **哪些机构在买**（机构专用席位的买方/卖方**家数**与净额）；
② **哪个营业部在买**（席位级金额、买卖方向、该席位 3 日跟买胜率）；
③ **哪个营业部长期强**（1/2/3/5/10 日窗口的涨幅与上涨概率排行）。

上游 `github.com/lemonche/capitalfarmer` 正是做这些的，但**35 个端点实测 32 个已死**
（302→东财首页 HTML / 6 字节 `120897` / ConnectTimeout；证据见
`D:\\DEEPSEEK\\_ext_repos\\capitalfarmer_probe\\PROBE_REPORT.md` 与
`capitalfarmer_probe2\\MODERN_REPORT.md`）。**仍成立的能力口径**已按本仓先例
（`eastmoney_spider` → `eastmoney_reports.py`）在现代端点上重实现，落进
「数据源软件」`store/lhb_seat/` 三个 parquet；本脚本**只负责落库**，不重跑口径。

★★ 三个必须在落库前处理掉的口径陷阱（证据见 `docs/数据源补全_capitalfarmer_20261004.md` §4）
-----------------------------------------------------------------------------------------
1. **`lhb_org` 的 `(trade_date, code)` 有重复**（实测 40 行里 8 行 dup）——
   同一票同日有**多条上榜原因**（不同 `explanation`）⇒ PK 必须含 `explanation`
   （实测 `(trade_date, code, explanation)` dup = 0）。按 `(trade_date, code)` 落库会**静默丢 8 行**。
2. **`lhb_org` 的 `buy_times/sell_times` 与 `buy_count/sell_count` 不恒等、不可互换**
   （实测 40 行里：**两边都有值且不同**者 buy 7 / sell 11 行，**单边 NULL** 者 buy 4 / sell 6 行；
   上游文档举的例 002463.SZ 是 `SELL_TIMES=3` 而 `SELL_COUNT=0` —— 该票不在这 40 行样本里）
   ⇒ **全套原始列都落，不合并、不改名、不互相填充**。
   ★口径提醒：pandas 的 `!=` 会把"两边都 NULL"也算成不同（buy 18 / sell 27 行），
   SQLite 的 `IS NOT` 不算 —— 两个数字都对，**引用时必须写明用哪种口径**。
3. ★★**`lhb_dept` 没有文档化的自然键**（真陷阱，别自作聪明）——
   实测重键计数：`(trade_date,code,dept_code,side)` dup=196 → 加 `dept_name` dup=190 →
   加 `trade_id` dup=80 → 再加 `explanation`+`change_type` **仍 dup=80**。
   看重复行样例：同一 `trade_id` / 同 code / 同 dept_name / 同 explanation，
   **只有 `buy`/`sell` 金额不同**（如 000002 机构专用 buy 94,843,250.41 与 83,927,206.72 两行）
   ⇒ 既**不能按 `(trade_id, dept)` 去重**（会丢行），也**不能把两行求和**（语义未知）。
   本脚本因此用**「全业务字段行指纹」做 PK**：
       `row_key = sha1("|".join(除 source 外的全部列))`
   实测 838 行 → 838 个唯一 row_key（dup = 0）。为什么这么定：指纹**只依赖上游给的字节**，
   不引入任何"我认为什么是键"的假设；上游哪天补出真键，指纹退化为"内容不变即幂等"仍然成立。

产出
----
`data/cache/lhb_full.db`（**既有库**，与 `lhb_detail` 同库）新增三张表：

| 表 | PK | 说明 |
|---|---|---|
| `lhb_org_daily` | `(trade_date, code, explanation)` | 机构买卖每日统计（保留全部原始列） |
| `lhb_dept_daily` | `row_key`（全业务字段 sha1） | 营业部席位明细 + `is_real_dept` 标记 |
| `lhb_dept_rank` | `(statistics_cycle, dept_code)` | 营业部窗口排行（★无日期列） |

单位：金额＝**元**；比例/涨幅＝**百分数**；`freecap` 疑为亿元（上游无说明，未逐条复核）。

★`is_real_dept`（`lhb_dept` 专有）：上游 `dept_code` 混了**非券商实体的类别聚合行**
（实测：`'0'` = 机构专用 141 行、`'99999'` = 机构/沪股通 4 行、
`'10000128629'` = 自然人/中小投资者/其他自然人 6 行 ⇒ 共 **151 行 / 18.02%**）。
本列标记「是否落在**真实券商席位代码空间**」：命中上述 3 个代码**或** `dept_name` 是类别名 → 0，其余 → 1
（实测 = 0 → 151 行 / = 1 → 687 行）。
★★**长度判据两次都不成立，别再试**：简报写的「6 位数字营业部码」实测 **0 / 838 行**；
我第一版改用的「8 位数字」也错 —— 11 位里 **114 行是真营业部**（28 个不同代码，
如 `10000399618 高盛(中国)证券…营业部`）⇒ 最终按**代码/名称实测枚举**判定（见 `PSEUDO_DEPT_CODES`）。
**伪行一律保留、只标记**（删了就没法审计）；`沪股通专用`/`深股通专用`/`总部`/`分公司` 这类
**有真实席位代码**的聚合行仍算 1，stats 里单独列出供消费方再筛。

用法
----
    python -X utf8 data/fetch_lhb_seat.py               # 增量幂等：按 PK 落库（重复跑行数不变）
    python -X utf8 data/fetch_lhb_seat.py --stats       # 行数/日期范围/机构家数分布/伪营业部占比
    python -X utf8 data/fetch_lhb_seat.py --dry-run     # 只看能落多少，不写库
    python -X utf8 data/fetch_lhb_seat.py --full        # 清空三表重建（**不得进计划任务**）
    python -X utf8 data/fetch_lhb_seat.py --start 2026-09-01 --end 2026-09-30

★失败三态：`store 缺文件` → 抛 `CapitalfarmerUnavailable`（exit 2）；
  `文件存在但 0 行` → 打印 `[空]` 并按正常退出（上游按规矩没数据，不是接口坏）；
  `写入失败` → exit 1。
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
# ★本脚本常被当脚本直接跑（`python data/fetch_lhb_seat.py`），那时仓库根不在 sys.path 上，
#   `from data.capitalfarmer_source import ...` 会 ModuleNotFoundError（本仓同款坑，见 fetch_north_flow.py）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import capitalfarmer_source as CS                                   # noqa: E402

# ---------------------------------------------------------------- 表定义
# 表名 → (逻辑名, PK 列)
TABLES: Dict[str, Tuple[str, List[str]]] = {
    "lhb_org_daily": ("lhb_org", ["trade_date", "code", "explanation"]),
    "lhb_dept_daily": ("lhb_dept", ["row_key"]),
    "lhb_dept_rank": ("lhb_dept_rank", ["statistics_cycle", "dept_code"]),
}

# 日期列（增量窗口过滤用）★lhb_dept_rank 没有日期列 ⇒ 只能整体覆盖
DATE_COL = {"lhb_org_daily": "trade_date", "lhb_dept_daily": "trade_date", "lhb_dept_rank": ""}

# 来自 store 之外、由本脚本生成的列（不进 row_key 指纹）
DERIVED_COLS = {"lhb_dept_daily": ["row_key", "is_real_dept"]}
TAIL_COLS = ["source", "updated_at"]

# ★★ `is_real_dept` 判定（**2026-10-04 实测枚举**，两次就地更正后的结论，见文档 §5）：
#   简报给的判据是「6 位数字营业部码」—— 实测 **0 / 838 行**是 6 位（`dept_code` 长度分布
#   = 1:141 / 5:4 / 8:573 / 11:120），照抄会把**全表**标成伪行。
#   我第一版改用「纯数字且长度=8」—— **也不成立**：11 位里有 **114 行是真营业部**
#   （如 `10000399618 高盛(中国)证券…营业部`、`10000125644 平安证券…营业部`，共 28 个不同代码）。
#   ⇒ 最终改用**代码/名称双条件实测枚举**：上游用 3 个特殊代码表示"非券商实体"的类别行，
#     且这些行的 `dept_name` 是**类别名**而不是券商名。两条都命中才算伪行（取并集更保守）。
#   实测命中：`'0'`→机构专用 141 行、`'99999'`→机构/沪股通 4 行、`'10000128629'`→自然人/
#   中小投资者/其他自然人 6 行 ⇒ 伪行 **151 行（18.02%）**、真行 **687 行**。
#   ★伪行**原样保留**（删了就没法审计），只标记；`沪股通专用`/`深股通专用`/`总部`/`分公司`
#     这些**有真实席位代码**的聚合行仍算 is_real_dept=1，stats 里单独列出供消费方再筛。
PSEUDO_DEPT_CODES = frozenset({"0", "99999", "10000128629"})
_CATEGORY_NAME = re.compile(r"^(机构专用|机构|沪股通|深股通|自然人|中小投资者|其他自然人)$")


def _is_real_dept(code: Any, name: Any) -> int:
    """1 = 落在真实券商席位代码空间（营业部/分公司/总部/通道专用）；0 = 上游的类别聚合行。"""
    c = "" if code is None else str(code)
    n = "" if name is None else str(name)
    if c in PSEUDO_DEPT_CODES:
        return 0
    if _CATEGORY_NAME.match(n):
        return 0
    return 1


def _db_path() -> Path:
    """落库路径（config/params.yaml → data.capitalfarmer.lhb_db 可覆盖）。"""
    return CS.db_path("lhb_db")


def _sha1_row(row: Sequence[Any]) -> str:
    """全业务字段行指纹：NULL 走空串，其余走 str()（与实测口径一致）。"""
    parts = []
    for v in row:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            parts.append("")
        else:
            parts.append(str(v))
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()


def _py(v: Any) -> Any:
    """numpy/pandas 标量 → sqlite 可写类型；NaN → None（★NULL 就是 NULL，不填 0）。"""
    if v is None:
        return None
    if isinstance(v, float):
        return None if pd.isna(v) else float(v)
    if isinstance(v, (int, str, bytes)):
        return int(v) if isinstance(v, bool) else v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):
        try:
            v = v.item()
        except Exception:                                            # noqa: BLE001
            pass
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return v if isinstance(v, (int, float, str, bytes)) else str(v)


def _sqltype(series: pd.Series) -> str:
    """pandas dtype → sqlite 列类型（object 一律 TEXT：可能混 str/None）。"""
    k = series.dtype.kind
    if k in ("i", "u", "b"):
        return "INTEGER"
    if k == "f":
        return "REAL"
    return "TEXT"


def _prepare(name: str, df: pd.DataFrame) -> Tuple[pd.DataFrame, List[str]]:
    """加派生列，返回（DataFrame, 库内列顺序）。★不改名、不去重、不 fillna。"""
    df = df.copy()
    if name == "lhb_dept_daily":
        biz = [c for c in df.columns if c not in ("source",)]          # 业务列＝除 source 外全部
        df["row_key"] = [_sha1_row(r) for r in df[biz].itertuples(index=False, name=None)]
        # is_real_dept：按**实测枚举**的代码/类别名判定（★长度判据已证伪，见文件头 PSEUDO_DEPT_CODES）
        df["is_real_dept"] = [_is_real_dept(c, n) for c, n in
                              zip(df["dept_code"], df["dept_name"])]
        # 把派生列插在业务列之后（可读性），source 保持在末尾之前
        cols = biz + DERIVED_COLS[name] + [c for c in df.columns if c == "source"]
        df = df[cols]
    return df, list(df.columns)


def _sync_schema(con: sqlite3.Connection, table: str, df: pd.DataFrame,
                 pk: List[str]) -> List[str]:
    """建表/补列（★动态：上游加字段不静默丢列），并保证 PK 上是 UNIQUE 索引。

    返回库内的完整列顺序。
    """
    cols = list(df.columns)
    have = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
    if not have:
        defs = ", ".join(f'"{c}" {_sqltype(df[c])}' for c in cols)
        con.execute(f'CREATE TABLE "{table}" ({defs})')
        have = cols
    else:
        for c in cols:
            if c in have:
                continue
            # 上游加了新列 → 显式补上（不静默丢）
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" {_sqltype(df[c])}')
            have.append(c)
            print(f"[schema] {table} 新增列 {c}（上游字段演进，自动跟上）")
    # ★尾部列（source / updated_at）由本脚本写、不在 store 里 ⇒ 也要在这里保证存在
    #   （首版漏了 updated_at，第一次真跑就 `table ... has no column named updated_at`，已修）
    for c in TAIL_COLS:
        if c not in have:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" TEXT')
            have.append(c)
    # ★PK 用 UNIQUE 索引表达：SQLite 的唯一索引冲突同样能被 INSERT OR REPLACE 消费，
    #   且避免"表已存在但当年没声明 PK"这种历史遗留。
    for c in pk:
        if c not in have:
            raise RuntimeError(f"{table} 的 PK 列 {c} 不在数据里（列={cols}）")
    idx = f"ux_{table}_pk"
    con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "{idx}" ON "{table}" ('
                + ", ".join(f'"{c}"' for c in pk) + ")")
    if len(pk) > 1:                       # 单列 PK 已有唯一索引，再加一个是纯冗余
        con.execute(f'CREATE INDEX IF NOT EXISTS "ix_{table}_date" ON "{table}" ('
                    + ", ".join(f'"{c}"' for c in pk[:2]) + ")")
    return have


def _assert_pk_notnull(table: str, df: pd.DataFrame, pk: List[str]) -> None:
    """★NULL 在 SQLite 唯一索引里**不去重** ⇒ PK 列有 NULL 就是「假主键」。"""
    bad = {c: int(df[c].isna().sum()) for c in pk if int(df[c].isna().sum())}
    if bad:
        raise RuntimeError(
            f"{table} 的 PK 列存在 NULL（{bad}）⇒ 唯一索引不会去重，必须先在写入器里处理；"
            f"不允许带着假主键落库")


def _write(con: sqlite3.Connection, table: str, df: pd.DataFrame, cols: List[str],
           source: str) -> int:
    """按 PK 幂等写入（INSERT OR REPLACE）。返回写入行数。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out_cols = [c for c in cols if c in df.columns] + [c for c in TAIL_COLS if c not in cols]
    out_cols = list(dict.fromkeys(out_cols))
    payload = []
    for r in df.itertuples(index=False, name=None):
        d = dict(zip(df.columns, [_py(v) for v in r]))
        d["source"] = source
        d["updated_at"] = now
        payload.append(tuple(d.get(c) for c in out_cols))
    con.executemany('INSERT OR REPLACE INTO "%s" (%s) VALUES (%s)'
                    % (table, ",".join(f'"{c}"' for c in out_cols),
                       ",".join("?" * len(out_cols))), payload)
    con.commit()
    return len(payload)


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    return con


# ---------------------------------------------------------------- 落库主流程
def ingest(tables: Optional[List[str]] = None, dry_run: bool = False, full: bool = False,
           start: str = "", end: str = "") -> Dict[str, Any]:
    """读 store → 落库。返回每个表的取数/写入行数与 store 摘要（供打印与文档引用）。"""
    want = tables or list(TABLES)
    con = _conn()
    res: Dict[str, Any] = {}
    try:
        for table in want:
            name, pk = TABLES[table]
            df = CS.LOADERS[name](must_exist=True)                 # ★缺文件抛错，不返回空表
            src = ""
            if "source" in df.columns and len(df):
                vals = [str(x) for x in df["source"].dropna().unique().tolist()]
                src = vals[0] if vals else ""
            n_store = int(len(df))
            dc = DATE_COL[table]
            if (start or end) and dc and dc in df.columns:
                s = df[dc].astype(str)
                if start:
                    df = df[s >= start]
                    s = df[dc].astype(str)
                if end:
                    df = df[s <= end]
                df = df.reset_index(drop=True)
            df, cols = _prepare(table, df)
            if not cols:
                print("[跳过] %s：store 文件既无行也无列，无法建表" % table)
                res[table] = {"store_rows": 0, "write_rows": 0, "date_min": "-",
                              "date_max": "-", "source": "", "skipped": True}
                continue
            _assert_pk_notnull(table, df, pk)
            dmin = dmax = "-"
            if dc and dc in df.columns and len(df):
                dmin, dmax = str(df[dc].min()), str(df[dc].max())
            res[table] = {"store_rows": n_store, "write_rows": int(len(df)),
                          "date_min": dmin, "date_max": dmax, "source": src}
            print("[取数] %s ← store/%s：%d 行%s（PK=%s）"
                  % (table, name, n_store,
                     ("，窗口 [%s,%s] 过滤后 %d 行" % (start or "-", end or "-", len(df)))
                     if (start or end) else "",
                     ",".join(pk)))
            if dry_run:
                print("[dry-run] %s 不落库" % table)
                continue
            have = _sync_schema(con, table, df, pk)
            if full:
                # ★--full：清表重建（否则历史里被上游删掉的键会残留）。刻意不进计划任务。
                n_del = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                con.execute(f'DELETE FROM "{table}"')
                con.commit()
                print("[full] %s 清表：删除 %d 行" % (table, n_del))
            n = _write(con, table, df, have, source=src or "capitalfarmer→东财datacenter")
            tot = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            pkdup = con.execute(
                'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
                % (",".join(f'"{c}"' for c in pk), table, ",".join(f'"{c}"' for c in pk))
            ).fetchone()[0]
            res[table].update({"written": n, "table_rows": int(tot), "pk_dup": int(pkdup)})
            print("[入库] %s %s → 写入 %d 行 / 表内合计 %d 行 / PK 重复 %d"
                  % (table, datetime.now().strftime("%Y-%m-%d"), n, tot, pkdup))
    finally:
        con.close()
    return res


def stats(tables: Optional[List[str]] = None) -> None:
    """供文档引用（★2026-10-04 实测）：每表行数 / 日期范围 / 机构家数分布 / 伪营业部占比。"""
    con = _conn()
    try:
        print("[统计] 实测时间 %s ｜ 库 %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), _db_path()))
        for table in (tables or list(TABLES)):
            name, pk = TABLES[table]
            ex = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                             (table,)).fetchone()
            if not ex:
                print("\n[%s] 表不存在（先跑一次落库）" % table)
                continue
            tot = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            dup = con.execute(
                'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
                % (",".join(f'"{c}"' for c in pk), table, ",".join(f'"{c}"' for c in pk))
            ).fetchone()[0]
            print("\n[%s] 行=%d ｜ PK(%s) 重复=%d ｜ source=%s"
                  % (table, tot, ",".join(pk), dup,
                     (con.execute(f'SELECT source FROM "{table}" LIMIT 1').fetchone() or [""])[0]))
            dc = DATE_COL[table]
            if dc:
                mn, mx, nd = con.execute(
                    f'SELECT MIN("{dc}"), MAX("{dc}"), COUNT(DISTINCT "{dc}") FROM "{table}"'
                ).fetchone()
                print("    日期(%s)：%s ~ %s ｜ 唯一日期 %s" % (dc, mn, mx, nd))
                print("    按日期行数（最多 10 天）:")
                for d, n in con.execute(
                        f'SELECT "{dc}", COUNT(*) FROM "{table}" GROUP BY 1 ORDER BY 1 LIMIT 10'):
                    print("      %s → %d" % (d, n))
            if table == "lhb_org_daily":
                print("    机构家数分布（BUY_TIMES / SELL_TIMES，★与 BUY_COUNT/SELL_COUNT 不恒等）:")
                for col in ("buy_times", "sell_times", "buy_count", "sell_count"):
                    dist = con.execute(
                        f'SELECT "{col}", COUNT(*) FROM "{table}" GROUP BY 1 ORDER BY 1').fetchall()
                    print("      %s: %s" % (col, ", ".join("%s→%d" % (a, b) for a, b in dist)))
                ne = con.execute(
                    f'SELECT SUM(buy_times IS NOT NULL AND buy_count IS NOT NULL AND buy_times<>buy_count), '
                    f'SUM((buy_times IS NULL) <> (buy_count IS NULL)), '
                    f'SUM(buy_times IS NULL AND buy_count IS NULL), '
                    f'SUM(sell_times IS NOT NULL AND sell_count IS NOT NULL AND sell_times<>sell_count), '
                    f'SUM((sell_times IS NULL) <> (sell_count IS NULL)), '
                    f'SUM(sell_times IS NULL AND sell_count IS NULL) '
                    f'FROM "{table}"').fetchone()
                # ★SQLite 的 `!=` 对 NULL 返回 NULL（不计入），pandas 的 `!=` 把 NULL 也算不同
                #   ⇒ 两套口径的"不恒等行数"天然不同，故这里把三类分开报，避免文档里出现无法复算的数。
                print("      buy_times vs buy_count：两边都有值且不同 = %s ｜ 单边 NULL = %s ｜ 两边 NULL = %s"
                      % (ne[0], ne[1], ne[2]))
                print("      sell_times vs sell_count：两边都有值且不同 = %s ｜ 单边 NULL = %s ｜ 两边 NULL = %s"
                      % (ne[3], ne[4], ne[5]))
                print("      （★口径：pandas 的 `!=` 会把\"两边都 NULL\"也算成不同（buy 18 / sell 27 行），"
                      "SQLite 的 `IS NOT` 不算；两者都对，引用时必须写明用哪种）")
                print("    上榜原因（explanation）数 = %s"
                      % con.execute(f'SELECT COUNT(DISTINCT explanation) FROM "{table}"').fetchone()[0])
            if table == "lhb_dept_daily":
                real, fake = con.execute(
                    'SELECT SUM(is_real_dept=1), SUM(is_real_dept=0) FROM lhb_dept_daily').fetchone()
                real, fake = int(real or 0), int(fake or 0)
                print("    伪营业部标记：is_real_dept=1 → %d 行（%.2f%%）｜ =0 → %d 行（%.2f%%）"
                      % (real, 100.0 * real / tot if tot else 0.0,
                         fake, 100.0 * fake / tot if tot else 0.0))
                print("    伪行的 dept_code / dept_name 明细（审计用，★原行保留未删）:")
                for c, nm, n in con.execute(
                        'SELECT dept_code, dept_name, COUNT(*) FROM lhb_dept_daily '
                        'WHERE is_real_dept=0 GROUP BY 1,2 ORDER BY 3 DESC'):
                    print("      %s | %s → %d 行" % (c, nm, n))
                print("    is_real_dept=1 但名字像通道/总部的行（不是营业部的聚合行）:")
                for c, nm, n in con.execute(
                        "SELECT dept_code, dept_name, COUNT(*) FROM lhb_dept_daily "
                        "WHERE is_real_dept=1 AND (dept_name LIKE '%专用%' OR dept_name LIKE '%总部%' "
                        "OR dept_name LIKE '%分公司%') GROUP BY 1,2 ORDER BY 3 DESC LIMIT 8"):
                    print("      %s | %s → %d 行" % (c, nm, n))
            if table == "lhb_dept_rank":
                print("    statistics_cycle 分布（★窗口统计，01=近一月/02=近三月/03=近六月/04=近一年）:")
                for c, n in con.execute(
                        'SELECT statistics_cycle, COUNT(*) FROM lhb_dept_rank GROUP BY 1 ORDER BY 1'):
                    print("      %s → %d 行" % (c, n))
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="龙虎榜席位级三表落库（store/lhb_seat → lhb_full.db）")
    ap.add_argument("--table", default="", help="只落某张表（lhb_org_daily/lhb_dept_daily/lhb_dept_rank）")
    ap.add_argument("--stats", action="store_true", help="只打印统计（不落库）")
    ap.add_argument("--dry-run", action="store_true", help="只取数不写库")
    ap.add_argument("--full", action="store_true", help="清空三表重建（★不得进计划任务）")
    ap.add_argument("--start", default="", help="仅落 trade_date >= YYYY-MM-DD（lhb_dept_rank 无日期列，忽略）")
    ap.add_argument("--end", default="", help="仅落 trade_date <= YYYY-MM-DD")
    args = ap.parse_args()

    tables = [args.table] if args.table else None
    if args.table and args.table not in TABLES:
        print("[失败] 未知表 %r；支持 %s" % (args.table, list(TABLES)))
        return 2
    if args.stats:
        stats(tables)
        return 0
    try:
        res = ingest(tables=tables, dry_run=args.dry_run, full=args.full,
                     start=args.start, end=args.end)
    except CS.CapitalfarmerUnavailable as e:
        print("[失败] 取数层不可用（缺 store 文件）：%s" % e)
        return 2
    if args.dry_run:
        print("[dry-run] 共 %d 张表，未落库" % len(res))
        return 0
    empt = [t for t, v in res.items() if v["write_rows"] == 0]
    if empt:
        print("[空] 以下表本次 0 行（★文件存在但上游按规矩没数据，不是接口坏）：%s" % ", ".join(empt))
    print("[结果] %s" % " ｜ ".join(
        "%s=%d 行(表内 %d)" % (t, v.get("written", 0), v.get("table_rows", -1)) for t, v in res.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""data/fetch_insti_hold.py — 机构持仓横截面落库（capitalfarmer 能力清单，2026-10-04 新增）

背景（为什么这是个真缺口 —— ★但不是"全库没有机构持仓"）
--------------------------------------------------------
上游 `github.com/lemonche/capitalfarmer`（老东财 API 封装库）**35 个端点实测 32 个已死**
（302→东财首页 HTML / 6 字节 `120897` / ConnectTimeout；证据见
`D:\\DEEPSEEK\\_ext_repos\\capitalfarmer_probe\\PROBE_REPORT.md`），但其
**「按机构类型 × 报告期的持仓横截面」口径仍成立**，已在现代端点
（`data.eastmoney.com/dataapi/zlsj/list`）上重实现，落进「数据源软件」`store/insti_hold/`。

⚠️**口径声明必须准确（不要把本表说成"填补空白"）**：
DSHQuant **不是**没有机构持仓 —— `data/cache/finance_ext.db::holder_num`
（**197,017 行 / 2017-06-30 ~ 2026-09-06 / 46 列**，按股票汇总、一次性静态迁移）早已存在。
本表与它的关系是**互补 / 可交叉校验**：
  * `holder_num` = **按股票**汇总的股东户数/机构家数（时间序列，静态迁移，不随期刷新）；
  * 本表 = **按 `org_type`（基金/QFII/社保/券商/保险/信托）× 报告期**的横截面，
    带 `holdcha`（增/减/不变/新进）与比例字段，**可随每期刷新**（走一键更新）。
⇒ 文档与 AGENTS.md 里一律写「互补/可交叉校验」，**禁止**写「填补空白」。

★★ 必须在落库前处理掉的口径陷阱（证据见 `docs/数据源补全_capitalfarmer_20261004.md` §4）
------------------------------------------------------------------------------------
1. **PK = `(report_date, org_type, code)`**（实测 dup=0）。★单独 `code` 会重复（同一票在
   不同 `org_type` 各一行）⇒ 按 code 去重会静默丢行。
2. **`total_shares` / `free_shares` / `free_market_cap` 跨行语义不自洽**（上游如此：
   同一 `org_type` 下这些列几乎逐行相同、却与 `hold_value` 不成比例）
   ⇒ **原样落列，不改名为"持股总数/流通股本"**，消费方自己判。
3. **上游列名是 `hould_num`（拼写错误），不是 `hold_num`**（★以文件为准；本次实测
   parquet 列为 `hould_num`，含义＝**持有家数**）。本表**原样保留 `hould_num`**，
   不加别名列 —— 改名会让"上游到底给了什么"再也查不出来。
4. **`holdcha` 是中文状态串**（实测 `减仓` / `增仓` / `不变` / `新进`），不是数值；
   数值变化量在 `holdcha_num`（股）/ `holdcha_value`（元）/ `holdcha_ratio`（百分数，可空）。
5. **`report_date` 上游带时间分量**（实测 `2026-06-30 00:00:00`）⇒ 落库前截断为 `YYYY-MM-DD`
   （浅口径归一：只切字符串，不改语义）。

产出
----
`data/cache/insti_hold.db::insti_hold`
    PK `(report_date, org_type, code)`
    列＝store parquet 全部列 + `source` + `updated_at`（缺列自动 `ALTER TABLE` 补上）。
    单位：股数＝股；`hold_value`/`holdcha_value`/`free_market_cap`＝元；`*_ratio`＝百分数。
    `org_type`：1 基金 / 2 QFII / 3 社保 / 4 券商 / 5 保险 / 6 信托。

★**写入语义（与本仓其它横截面一致）**：默认**按报告期覆盖**
（`DELETE WHERE report_date IN (本次文件里的报告期)` → 再按 PK 写入）。
为什么不是纯 append：上游一次只给"某些 org_type"（本次实测只给到 type 3），
若只 append，上一轮灌进去的 type 1 行会**永久残留**，表里就出现"上游已经不再提供"的数据。
⇒ 按报告期覆盖既幂等（重跑行数不变）又**忠实反映当前 store 的内容**。
`--full` 清表重建；`--start/--end` 按报告期过滤。

用法
----
    python -X utf8 data/fetch_insti_hold.py             # 增量幂等（按报告期覆盖）
    python -X utf8 data/fetch_insti_hold.py --stats     # 每 (报告期,机构类型) 行数与日期范围
    python -X utf8 data/fetch_insti_hold.py --dry-run
    python -X utf8 data/fetch_insti_hold.py --full      # 清表重建（★不得进计划任务）

★失败三态：缺 store 文件 → `CapitalfarmerUnavailable`（exit 2）；文件存在但 0 行 → `[空]` 正常退出；
  写入失败 → exit 1。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import capitalfarmer_source as CS                                   # noqa: E402

TABLE = "insti_hold"
PK = ["report_date", "org_type", "code"]
TAIL_COLS = ["source", "updated_at"]


def _db_path() -> Path:
    return CS.db_path("insti_hold_db")


def _py(v: Any) -> Any:
    """numpy/pandas 标量 → sqlite 可写类型；NaN → None（★NULL 就是 NULL）。"""
    if v is None:
        return None
    if isinstance(v, float):
        return None if pd.isna(v) else float(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, str, bytes)):
        return v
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
    k = series.dtype.kind
    if k in ("i", "u", "b"):
        return "INTEGER"
    if k == "f":
        return "REAL"
    return "TEXT"


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    """★只做浅口径归一：`report_date` 截断到日（实测上游带 `00:00:00`）。其余列一律原样。"""
    df = df.copy()
    if "report_date" in df.columns:
        df["report_date"] = df["report_date"].astype("string").str.slice(0, 10)
    return df


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    return con


def _sync_schema(con: sqlite3.Connection, df: pd.DataFrame) -> List[str]:
    cols = list(df.columns)
    have = [r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')]
    if not have:
        defs = ", ".join(f'"{c}" {_sqltype(df[c])}' for c in cols)
        con.execute(f'CREATE TABLE "{TABLE}" ({defs})')
        have = cols
    else:
        for c in cols:
            if c not in have:
                con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "{c}" {_sqltype(df[c])}')
                have.append(c)
                print(f"[schema] {TABLE} 新增列 {c}（上游字段演进，自动跟上）")
    # ★尾部列（source / updated_at）由本脚本写、不在 store 里 ⇒ 也要在这里保证存在
    for c in TAIL_COLS:
        if c not in have:
            con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "{c}" TEXT')
            have.append(c)
    for c in PK:
        if c not in have:
            raise RuntimeError(f"{TABLE} 的 PK 列 {c} 不在数据里（列={cols}）")
    con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "ux_{TABLE}_pk" ON "{TABLE}" ('
                + ", ".join(f'"{c}"' for c in PK) + ")")
    con.execute(f'CREATE INDEX IF NOT EXISTS "ix_{TABLE}_date" ON "{TABLE}" ("report_date")')
    return have


def _assert_pk_notnull(df: pd.DataFrame) -> None:
    """★NULL 在 SQLite 唯一索引里不去重 ⇒ PK 有 NULL 就是假主键，必须先处理。"""
    bad = {c: int(df[c].isna().sum()) for c in PK if int(df[c].isna().sum())}
    if bad:
        raise RuntimeError(f"{TABLE} 的 PK 列存在 NULL（{bad}）⇒ 假主键，拒绝落库")


def ingest(dry_run: bool = False, full: bool = False,
           start: str = "", end: str = "") -> Dict[str, Any]:
    df = CS.insti_hold(must_exist=True)                            # ★缺文件抛错
    res: Dict[str, Any] = {"store_rows": int(len(df))}
    src = ""
    if "source" in df.columns and len(df):
        vals = [str(x) for x in df["source"].dropna().unique().tolist()]
        src = vals[0] if vals else ""
    df = _normalize(df)
    if (start or end) and "report_date" in df.columns:
        s = df["report_date"].astype("string")
        if start:
            df = df[s >= start]
            s = df["report_date"].astype("string")
        if end:
            df = df[s <= end]
        df = df.reset_index(drop=True)
    if not len(df.columns):
        print("[跳过] store 文件既无行也无列")
        return res
    _assert_pk_notnull(df)
    periods = sorted({str(x) for x in df["report_date"].dropna().unique().tolist()})
    print("[取数] store/insti_hold：%d 行｜报告期 %s｜org_type %s"
          % (res["store_rows"], periods or ["-"],
             sorted({str(x) for x in df["org_type"].dropna().unique().tolist()})))
    res.update({"report_dates": periods, "write_rows": int(len(df)), "source": src})

    con = _conn()
    try:
        have = _sync_schema(con, df) if not dry_run else list(df.columns)
        if dry_run:
            print("[dry-run] %s 不落库（待写 %d 行）" % (TABLE, len(df)))
            return res
        if full:
            n_del = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
            con.execute(f'DELETE FROM "{TABLE}"')
            con.commit()
            print("[full] %s 清表：删除 %d 行" % (TABLE, n_del))
        elif periods:
            # ★按报告期覆盖：上游这次没给的 org_type 必须随之消失，否则表里留下"上游已不再提供"的行
            q = ",".join("?" * len(periods))
            n_del = con.execute(
                f'SELECT COUNT(*) FROM "{TABLE}" WHERE report_date IN ({q})', periods).fetchone()[0]
            con.execute(f'DELETE FROM "{TABLE}" WHERE report_date IN ({q})', periods)
            con.commit()
            print("[覆盖] %s 报告期 %s 旧行删除 %d 行（再按 PK 写入本次内容）"
                  % (TABLE, periods, n_del))
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        out_cols = list(dict.fromkeys([c for c in have if c in df.columns]
                                      + [c for c in TAIL_COLS if c not in have]))
        payload = []
        for r in df.itertuples(index=False, name=None):
            d = dict(zip(df.columns, [_py(v) for v in r]))
            d["source"] = src or "capitalfarmer→东财datacenter"
            d["updated_at"] = now
            payload.append(tuple(d.get(c) for c in out_cols))
        con.executemany('INSERT OR REPLACE INTO "%s" (%s) VALUES (%s)'
                        % (TABLE, ",".join(f'"{c}"' for c in out_cols),
                           ",".join("?" * len(out_cols))), payload)
        con.commit()
        tot = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        dup = con.execute(
            'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
            % (",".join(f'"{c}"' for c in PK), TABLE, ",".join(f'"{c}"' for c in PK))
        ).fetchone()[0]
        res.update({"written": len(payload), "table_rows": int(tot), "pk_dup": int(dup)})
        print("[入库] %s %s → 写入 %d 行 / 表内合计 %d 行 / PK 重复 %d"
              % (TABLE, datetime.now().strftime("%Y-%m-%d"), len(payload), tot, dup))
    finally:
        con.close()
    return res


def stats() -> None:
    """供文档引用（★2026-10-04 实测）：每 (报告期, 机构类型) 行数与日期范围。"""
    con = _conn()
    try:
        print("[统计] 实测时间 %s ｜ 库 %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), _db_path()))
        ex = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                         (TABLE,)).fetchone()
        if not ex:
            print("[%s] 表不存在（先跑一次落库）" % TABLE)
            return
        tot = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        mn, mx = con.execute(f'SELECT MIN(report_date), MAX(report_date) FROM "{TABLE}"').fetchone()
        dup = con.execute(
            'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
            % (",".join(f'"{c}"' for c in PK), TABLE, ",".join(f'"{c}"' for c in PK))
        ).fetchone()[0]
        ncode = con.execute(f'SELECT COUNT(DISTINCT code) FROM "{TABLE}"').fetchone()[0]
        print("[%s] 行=%d ｜ 唯一 code=%d ｜ PK(%s) 重复=%d ｜ 报告期 %s ~ %s ｜ source=%s"
              % (TABLE, tot, ncode, ",".join(PK), dup, mn, mx,
                 (con.execute(f'SELECT source FROM "{TABLE}" LIMIT 1').fetchone() or [""])[0]))
        print("报告期 | org_type | org_type_name | 行数 | 唯一 code | holdcha 分布")
        for rd, ot, otn, n, nc in con.execute(
                f'SELECT report_date, org_type, MAX(org_type_name), COUNT(*), COUNT(DISTINCT code) '
                f'FROM "{TABLE}" GROUP BY report_date, org_type ORDER BY report_date, org_type'):
            dist = con.execute(
                f'SELECT holdcha, COUNT(*) FROM "{TABLE}" WHERE report_date=? AND org_type=? '
                f'GROUP BY 1 ORDER BY 2 DESC', (rd, ot)).fetchall()
            print("%s | %s | %s | %d | %d | %s"
                  % (rd, ot, otn, n, nc,
                     ", ".join("%s→%d" % (a if a is not None else "NULL", b) for a, b in dist)))
        print("列清单（★`hould_num` 是上游拼写，含义＝持有家数；未改名）：")
        print("  " + ", ".join(r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')))
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="机构持仓横截面落库（store/insti_hold → insti_hold.db）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--full", action="store_true", help="清表重建（★不得进计划任务）")
    ap.add_argument("--start", default="", help="仅落 report_date >= YYYY-MM-DD")
    ap.add_argument("--end", default="", help="仅落 report_date <= YYYY-MM-DD")
    args = ap.parse_args()
    if args.stats:
        stats()
        return 0
    try:
        res = ingest(dry_run=args.dry_run, full=args.full, start=args.start, end=args.end)
    except CS.CapitalfarmerUnavailable as e:
        print("[失败] 取数层不可用（缺 store 文件）：%s" % e)
        return 2
    if args.dry_run:
        return 0
    if res.get("write_rows", 0) == 0:
        print("[空] 本次 0 行（★文件存在但上游按规矩没数据，不是接口坏）")
    print("[结果] %s" % " ｜ ".join("%s=%s 行(表内 %s)"
                                    % (k, res.get(k), res.get("table_rows"))
                                    for k in ("store_rows", "write_rows") if k in res))
    return 0


if __name__ == "__main__":
    sys.exit(main())

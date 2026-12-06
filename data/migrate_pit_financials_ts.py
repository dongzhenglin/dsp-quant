# -*- coding: utf-8 -*-
"""data/migrate_pit_financials_ts.py —— financials_ts 双时态列补全 ★2026-10-03 新增

要解决的实测问题
----------------
审计实测（2026-10-03）：
  · `finance_ts.db::financials_ts` 的主键是 `(code, end_date)`，**一个报告期只存一行**
    ⇒ 更正/追溯重述在物理上**不可能共存**，库里留下的是最新重述值，
    用这个值回填 5 年前的历史就是**重述前视**，而且**不可检测**；
  · `ann_date` 修正过的 105,214 行里，`ext_direct`（东财 NOTICE_DATE 直采、
    权威）只有 36,976 行（35.1%），其余 68,236 行是**推导**出来的
    （`derived_prev_period` 27,312 / `derived_strict` 20,775 / `derived_no_authority` 20,149）；
    下游全部读同一个 `ann_date` 列，**无法区分「真公告日」与「推出来的日子」**。

本脚本做什么（**加列，不重排表**）
----------------------------------
1. `ann_date_source`  ← 从 `financials_ts_anndate_audit.method` 映射
   （`ext_direct` → `announcement_direct`；`derived_*` → `derived_*`；
    空/未命中 → `original`）。这是本次最关键的一列：有了它，下游可以
   「只用权威公告日」跑严格回测，而不是整体弃用 `ann_date`。
2. `available_at`     ← 有权威公告日时 = `ann_date`；推导行**保持 NULL**
   （NULL = 未知，绝不解释成「公告日就可用」——这是 CNEquity `domain/pit.py` 的教训：
    早期版本让不可用的时间戳回落成字面值，结果把「没人考虑过 PIT」读成「PIT 精确」）。
3. `source_published_at` ← 权威行 = `ann_date`；推导行 NULL。
4. `observed_at` / `revision_id` ← NULL（本库**从未**按日累积观察时刻，
   无法事后追认；显式留 NULL 而不是编一个值）。

**刻意不做的事**：不伪造历史 vintage。真正的严格 PIT 需要**从今天起按日累积**
每次抓取的事实快照，那是新建机制，不是给旧表加列。

用法
----
  python data/migrate_pit_financials_ts.py --dry-run   # 只报告，不改数据（默认）
  python data/migrate_pit_financials_ts.py --apply     # 执行（自动备份 + 幂等）
  python data/migrate_pit_financials_ts.py --rollback  # 从备份表回滚
  python data/migrate_pit_financials_ts.py --verify    # 只读校验一致性
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "finance_ts.db"
TABLE = "financials_ts"
AUDIT = "financials_ts_anndate_audit"
BAK = "financials_ts_pit_bak"

NEW_COLUMNS: tuple[tuple[str, str], ...] = (
    ("ann_date_source", "TEXT"),
    ("available_at", "TEXT"),
    ("source_published_at", "TEXT"),
    ("observed_at", "TEXT"),
    ("revision_id", "TEXT"),
)

# 审计表的 method → 规范来源标签。默认（未命中）= 'original'，即「本来就在，
# 未经那次修正」，其权威性未知，所以 available_at 同样留 NULL。
METHOD_MAP = {
    "ext_direct": "announcement_direct",
    "derived_prev_period": "derived_prev_period",
    "derived_strict": "derived_strict",
    "derived_no_authority": "derived_no_authority",
    "sentinel_to_null": "sentinel_cleared",
}
AUTHORITATIVE = ("announcement_direct",)

# ★审计表对同一个 (code, period) 有**多行不同 method**（实测：105,214 行只覆盖
#   58,289 个 (code,period)，即同一期最多 3 种派生法各留一行）。
#   所以必须显式声明**优先级**，让结果与行的遍历顺序无关：
#   权威公告日 > 严格规则推导 > 规则推导 > 无权威依据。
#   一个按顺序 UPDATE 的实现会「谁先跑到谁写」，同一次迁移在不同机器上可能给出不同答案。
METHOD_PRECEDENCE = ("ext_direct", "derived_strict", "derived_prev_period",
                     "derived_no_authority", "sentinel_to_null")


def _audit_dedup_sql() -> str:
    """把审计表压成每个 (code, 规范期次) 一行，method 取优先级最高者。"""
    when = " ".join(f"WHEN '{m}' THEN {i}" for i, m in enumerate(METHOD_PRECEDENCE))
    return f"""
        SELECT code,
               replace(period,'-','') AS p,
               MIN(CASE method {when} ELSE 99 END) AS rank
          FROM "{AUDIT}"
         GROUP BY code, replace(period,'-','')
    """


def _rank_to_tag(rank: int) -> str:
    if 0 <= rank < len(METHOD_PRECEDENCE):
        return METHOD_MAP.get(METHOD_PRECEDENCE[rank], "original")
    return "original"


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(str(DB), timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


def _exists(con, name: str) -> bool:
    return con.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name=?", (name,)).fetchone()[0] > 0


def _columns(con, table: str) -> list[str]:
    return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]


def report(con) -> dict:
    cols = _columns(con, TABLE)
    n = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
    out = {"rows": n, "columns": cols, "new_present": [c for c, _ in NEW_COLUMNS if c in cols]}
    if "ann_date_source" in cols:
        out["source_dist"] = dict(con.execute(
            f'SELECT ann_date_source, COUNT(*) FROM "{TABLE}" GROUP BY ann_date_source'))
        out["available_at_null"] = con.execute(
            f'SELECT COUNT(*) FROM "{TABLE}" WHERE available_at IS NULL').fetchone()[0]
    return out


def migrate(dry: bool) -> int:
    if not DB.exists():
        print(f"!! 找不到 {DB}")
        return 2
    con = _conn()
    try:
        before = report(con)
        print(f"库文件 : {DB}")
        print(f"当前列 : {before['columns']}")
        print(f"行数   : {before['rows']}")
        if before["new_present"]:
            print(f"已存在的新列: {before['new_present']}（幂等，将只补齐缺失部分）")
        have_audit = _exists(con, AUDIT)
        print(f"审计表 {AUDIT}: {'存在' if have_audit else '缺失'}")

        if dry:
            # 预估分布（**用去重后的审计子查询**，否则同一期的多种 method 会把行数放大）
            if have_audit:
                q = f"""SELECT COALESCE(a.rank, 99) AS rk, COUNT(*)
                        FROM "{TABLE}" t
                        LEFT JOIN ({_audit_dedup_sql()}) a
                          ON a.code = t.code AND a.p = replace(t.end_date,'-','')
                        GROUP BY rk ORDER BY 2 DESC"""
                print("\n将写入的 ann_date_source 分布（预估，已按优先级去重）：")
                tot = 0
                for rk, c in con.execute(q):
                    tag = _rank_to_tag(int(rk))
                    src = "未命中审计表" if int(rk) == 99 else METHOD_PRECEDENCE[int(rk)]
                    print(f"   audit.method={src:22s} → {tag:24s} {c}")
                    tot += c
                print(f"   合计 {tot}（应等于表行数 {before['rows']}）")
                print(f"   其中权威可用（available_at 将被填充）: "
                      f"{sum(c for rk, c in con.execute(q) if _rank_to_tag(int(rk)) in AUTHORITATIVE)}")
            print("\n[dry-run] 未做任何修改。加 --apply 执行。")
            return 0

        # ---------- 备份 ----------
        if not _exists(con, BAK):
            t0 = time.time()
            con.execute(f'CREATE TABLE "{BAK}" AS SELECT * FROM "{TABLE}"')
            con.commit()
            print(f"\n已备份 → {BAK}（{con.execute(f'SELECT COUNT(*) FROM \"{BAK}\"').fetchone()[0]} 行，"
                  f"{time.time()-t0:.1f}s）")
        else:
            print(f"\n备份表 {BAK} 已存在，跳过备份")

        # ---------- 加列 ----------
        for col, typ in NEW_COLUMNS:
            if col in _columns(con, TABLE):
                print(f"  列已存在，跳过: {col}")
                continue
            t0 = time.time()
            con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "{col}" {typ}')
            con.commit()
            print(f"  + {col} {typ}  ({time.time()-t0:.1f}s)")

        # ---------- 填 ann_date_source（单条 UPDATE，靠 join 去重子查询，顺序无关）----------
        t0 = time.time()
        con.execute(f'UPDATE "{TABLE}" SET ann_date_source=NULL')
        con.commit()
        if have_audit:
            cur = con.execute(f"""
                UPDATE "{TABLE}"
                   SET ann_date_source = CASE a.rank
                        WHEN 0 THEN 'announcement_direct'
                        WHEN 1 THEN 'derived_strict'
                        WHEN 2 THEN 'derived_prev_period'
                        WHEN 3 THEN 'derived_no_authority'
                        WHEN 4 THEN 'sentinel_cleared'
                        ELSE 'original' END
                  FROM ({_audit_dedup_sql()}) a
                 WHERE a.code = "{TABLE}".code
                   AND a.p = replace("{TABLE}".end_date,'-','')""")
            print(f"  ann_date_source 由审计表填充          {cur.rowcount}（{time.time()-t0:.1f}s）")
        cur = con.execute(f'UPDATE "{TABLE}" SET ann_date_source=? WHERE ann_date_source IS NULL',
                          ("original",))
        con.commit()
        print(f"  ann_date_source=original{'':16s} {cur.rowcount}")

        # ---------- 填 available_at / source_published_at（只对权威行）----------
        placeholders = ",".join("?" for _ in AUTHORITATIVE)
        cur = con.execute(
            f"""UPDATE "{TABLE}"
                SET available_at = ann_date,
                    source_published_at = ann_date
                WHERE ann_date IS NOT NULL AND ann_date <> ''
                  AND ann_date_source IN ({placeholders})""", AUTHORITATIVE)
        con.commit()
        print(f"  available_at 已填（权威行）          {cur.rowcount}")
        left_null = con.execute(
            f'SELECT COUNT(*) FROM "{TABLE}" WHERE available_at IS NULL').fetchone()[0]
        print(f"  available_at 保持 NULL 的行          {left_null}"
              f"   ← 推导/未知：**NULL 表示未知，不是「公告日就可用」**")

        # ---------- 索引（严格 PIT 查询会按它过滤）----------
        con.execute(f'CREATE INDEX IF NOT EXISTS idx_fin_ts_ann_source '
                    f'ON "{TABLE}"(ann_date_source)')
        con.commit()
        print("  + 索引 idx_fin_ts_ann_source")
        return 0
    finally:
        con.close()


def verify() -> int:
    con = _conn()
    try:
        cols = _columns(con, TABLE)
        missing = [c for c, _ in NEW_COLUMNS if c not in cols]
        if missing:
            print(f"!! 缺列: {missing}（先跑 --apply）")
            return 1
        n = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        nulls = con.execute(
            f'SELECT SUM(ann_date_source IS NULL), SUM(available_at IS NULL) FROM "{TABLE}"').fetchone()
        print(f"行数                    : {n}")
        print(f"ann_date_source 为空    : {nulls[0]}")
        print(f"available_at 为空       : {nulls[1]}  （推导/未知行，符合预期）")
        print("\nann_date_source 分布：")
        for r in con.execute(f'SELECT ann_date_source, COUNT(*) FROM "{TABLE}" '
                             f'GROUP BY 1 ORDER BY 2 DESC'):
            print(f"   {str(r[0]):26s} {r[1]}")
        # 一致性：权威行的 available_at 必须等于 ann_date
        bad = con.execute(
            f"""SELECT COUNT(*) FROM "{TABLE}"
                WHERE ann_date_source='announcement_direct'
                  AND (available_at IS NULL OR available_at <> ann_date)""").fetchone()[0]
        print(f"\n一致性检查：权威行 available_at != ann_date 的行数 = {bad}"
              f"  {'✓ 通过' if bad == 0 else '✗ 不一致'}")
        # 越界检查：available_at 不得晚于 ann_date（同一事实不可能晚于公告）
        future = con.execute(
            f'SELECT COUNT(*) FROM "{TABLE}" WHERE available_at IS NOT NULL '
            f'AND available_at > ann_date').fetchone()[0]
        print(f"越界检查：available_at > ann_date 的行数 = {future}"
              f"  {'✓ 通过' if future == 0 else '✗ 存在未来才可用的行'}")
        return 0 if (bad == 0 and future == 0 and nulls[0] == 0) else 1
    finally:
        con.close()


def rollback() -> int:
    con = _conn()
    try:
        if not _exists(con, BAK):
            print(f"!! 没有备份表 {BAK}，无法回滚")
            return 2
        n = con.execute(f'SELECT COUNT(*) FROM "{BAK}"').fetchone()[0]
        cols_bak = _columns(con, BAK)
        print(f"备份表 {BAK}: {n} 行，列 {cols_bak}")
        for col, _ in NEW_COLUMNS:
            if col in cols_bak:
                continue
            con.execute(f'ALTER TABLE "{BAK}" ADD COLUMN "{col}" TEXT')
        con.execute(f'DROP TABLE "{TABLE}"')
        con.execute(f'ALTER TABLE "{BAK}" RENAME TO "{TABLE}"')
        con.commit()
        print(f"已从备份回滚 → {TABLE}（{n} 行）")
        return 0
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="financials_ts 双时态列补全")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="只报告（默认）")
    g.add_argument("--apply", action="store_true", help="执行迁移")
    g.add_argument("--rollback", action="store_true", help="从备份回滚")
    g.add_argument("--verify", action="store_true", help="只读校验")
    args = ap.parse_args(argv)
    if args.apply:
        return migrate(dry=False)
    if args.rollback:
        return rollback()
    if args.verify:
        return verify()
    return migrate(dry=True)


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
r"""data/ensure_indexes.py — 幂等地补齐「性能索引」，并**自检冗余/前缀冗余索引**（默认只出清单）。

## 为什么需要它（性能侧）
`bars.db::daily_bar`（3,885 万行 / 7.2 GB）原先只有两个**以 code 为前导**的索引：
    · `idx_daily_bar(code, adjust, date)`
    · `sqlite_autoindex_daily_bar_1(code, date, adjust)` (UNIQUE)
于是所有「按 `adjust` + `date` 过滤」的查询都退化成**全表扫描**（实测 2026-10-03）：
    · `data/build_minute_factors.py::load_preclose_map()`
      `WHERE adjust='qfq' AND date IN (...)`  → **SCAN**（冷缓存 65 s / 热缓存 8 s）
    · 任何 `WHERE adjust='qfq' AND date=?`（单日取全市场）→ **SCAN**
新增 `(adjust, date)` 索引后，二者都变成 seek/range：
    · `adjust='qfq' AND date IN (…)` → 逐日 seek
    · `adjust='qfq' AND date BETWEEN ? AND ?` → 连续范围扫描
    · `SELECT MAX(date) WHERE adjust='qfq'` → 子树末端 O(log n)

## 设计取舍（为什么是 (adjust, date) 而不是 (date, adjust)）
本仓库所有行情查询都**先按 adjust 分区、再按 date 过滤**（qfq / none / hfq 三口径同库），
`(adjust, date)` 对三类模式都最优：等值 date、date IN、date 区间；`(date, adjust)` 对
`date BETWEEN` 这种跨年区间要按日期逐段回表过滤 adjust，代价更高。

## ★2026-10-04 D9 / L1 修复
  · **D9【MEDIUM】冗余索引自检**：审计实测 1 组「列完全相同」（`lhb_full.db::lhb_dept_rank` 的
    `ix_lhb_dept_rank_date` vs `ux_lhb_dept_rank_pk`）+ 13 组「严格前缀冗余」
    （短索引是另一索引的前缀，纯浪费；含 `minute.db::minute_1m/minutes_5m` 的 `(code)` 索引
    —— 那是 **1.27 亿行 / 3,884 万行**的表，白占磁盘）。
    本文件现在会**通用地**检测这两类冗余（不硬编码表名，符合"会变的东西不写死"）并给出
    `DROP INDEX` 清单，**默认只打印、绝不执行**：DROP 是写操作，27 GB 库还要额外空间，
    由 Lead 决定什么时候做。
    注：本文件 `INDEXES` 里自己定义的那一条索引经自检**不是**冗余项 ⇒ 没有需要删除的定义；
    存量冗余来自其它写入方（各 fetch_* / build_*），清单交人工执行。
  · **L1【LOW】**：原实现演练（不加 `--apply`）也开**读写**连接（`:92 sqlite3.connect(str(BARS))`）
    ⇒ 对 8 GB 库取写锁、挂 -wal/-shm，甚至可能触发日志恢复。现在演练一律 `mode=ro`：
    只读连接**不能**改结构，从根上保证"演练不写盘"。

## 用法
```bat
%PY% data\ensure_indexes.py                    rem 演练：只报告现状/查询计划 + 冗余清单（只读）
%PY% data\ensure_indexes.py --apply            rem 建索引（幂等）+ ANALYZE + 复测
%PY% data\ensure_indexes.py --redundancy-json out.json   rem 冗余清单落 JSON（交人工执行）
%PY% data\ensure_indexes.py --no-redundancy     rem 跳过冗余自检（只看 bars.db 性能）
```
**回滚**：`DROP INDEX idx_daily_bar_adjust_date;`（纯附加结构，不动任何数据行）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
BARS = CACHE / "bars.db"
# 冗余自检的扫描根（与 data/data_contract.py::DB_ROOTS 同口径，去掉子目录以控时间）
REDUNDANCY_ROOTS = ("cache", "cache_rebuild", "cache_scratch2", "demo")

# (索引名, 表, 列, 用途说明)
INDEXES = [
    ("idx_daily_bar_adjust_date", "daily_bar", "adjust, date",
     "adjust+date 过滤（load_preclose_map / 单日全市场 / 日期区间）"),
]

PLANS = [
    ("load_preclose_map：adjust=qfq AND date IN (3 日)",
     "SELECT date, code, preclose FROM daily_bar WHERE adjust='qfq' AND date IN "
     "('2026-09-%02d','2026-09-%02d','2026-09-30')" % (28, 29)),
    ("单日全市场：adjust=qfq AND date=?",
     "SELECT code, close FROM daily_bar WHERE adjust='qfq' AND date='2026-09-30'"),
    ("MAX(date) WHERE adjust=qfq",
     "SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'"),
    ("按 code（既有索引，应不变）",
     "SELECT date, close FROM daily_bar WHERE code='600519.SH' AND adjust='qfq'"),
]


def show_plans(con, tag):
    print(f"\n--- 查询计划（{tag}）")
    for label, q in PLANS:
        print(f"  {label}")
        try:
            for r in con.execute("EXPLAIN QUERY PLAN " + q):
                print(f"      {r[3] if len(r) > 3 else r}")
        except Exception as e:                                    # noqa: BLE001
            print(f"      ERR {e}")


def time_query(con, q, params=()):
    t0 = time.time()
    n = len(con.execute(q, params).fetchall())
    return time.time() - t0, n


def connect_ro(path) -> sqlite3.Connection:
    """★L1：演练/自检一律只读（走 ro_connect 守卫；immutable 只在安全时使用）。"""
    from data.ro_connect import connect_ro
    return connect_ro(path, timeout=60)


# ─────────────────────── ★D9 冗余索引自检（只出清单，不 DROP）───────────────────────
def analyze_indexes(con: sqlite3.Connection, db_name: str) -> list[dict]:
    """通用冗余检测：① 列清单完全相同 ② 严格前缀冗余。

    为什么通用而不是硬编码那 14 组：索引会随各 fetch_* 写入方变动，
    写死的清单第二天就过期（"会变的东西不写死"，AGENTS 架构铁律 1）。
    为什么只报不删：`DROP INDEX` 是写操作；1.27 亿行 / 27 GB 的库还需要额外空间与停机窗口。
    """
    out: list[dict] = []
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    except sqlite3.Error:
        return out
    for t in tables:
        try:
            idxs = []
            for r in con.execute(f'PRAGMA index_list("{t}")'):
                name, uniq, origin = r[1], bool(r[2]), (r[3] if len(r) > 3 else "c")
                cols = [x[2] for x in con.execute(f'PRAGMA index_info("{name}")')]
                if cols:
                    idxs.append({"name": name, "unique": uniq, "origin": origin, "cols": cols})
        except sqlite3.Error:
            continue
        # ① 完全相同列清单
        seen: dict[tuple, list[dict]] = {}
        for ix in idxs:
            seen.setdefault(tuple(c.lower() for c in ix["cols"]), []).append(ix)
        for key, grp in seen.items():
            if len(grp) < 2:
                continue
            # 保留：优先 UNIQUE（它同时承担唯一性约束），其次非 autoindex
            keep = sorted(grp, key=lambda x: (not x["unique"], x["origin"] != "c", x["name"]))[0]
            for ix in grp:
                if ix is keep:
                    continue
                out.append(_rec(db_name, t, "exact_duplicate", ix, keep))
        # ② 严格前缀冗余
        for short in idxs:
            if short["unique"]:
                continue                      # UNIQUE 索引可能承担约束，不能凭前缀就删
            if short["origin"] != "c":
                continue                      # PK/UNIQUE 约束的隐式 autoindex 不可 DROP
            sc = [c.lower() for c in short["cols"]]
            for long in idxs:
                lc = [c.lower() for c in long["cols"]]
                if long["name"] == short["name"] or len(lc) <= len(sc):
                    continue
                if lc[:len(sc)] == sc:
                    out.append(_rec(db_name, t, "prefix_redundant", short, long))
                    break
    return out


def _rec(db_name, table, kind, redundant, kept) -> dict:
    droppable = redundant["origin"] == "c" and not redundant["unique"]
    return {
        "db": db_name, "table": table, "kind": kind,
        "redundant_index": redundant["name"],
        "redundant_cols": redundant["cols"], "redundant_unique": redundant["unique"],
        "redundant_origin": redundant["origin"],
        "kept_index": kept["name"], "kept_cols": kept["cols"], "kept_unique": kept["unique"],
        "droppable": droppable,
        "sql": f'DROP INDEX "{redundant["name"]}";' if droppable else "",
        "note": "" if droppable else "非普通索引（UNIQUE/约束隐式索引）⇒ 不可直接 DROP，需迁移约束",
    }


def scan_redundancy(roots=REDUNDANCY_ROOTS, verbose=True) -> list[dict]:
    """只读扫描各数据根的冗余索引（默认全部返回，不执行任何 DROP）。"""
    found: list[dict] = []
    for root in roots:
        d = BASE / "data" / root
        if not d.exists():
            continue
        for db in sorted(d.glob("*.db")):
            try:
                con = connect_ro(db)
            except Exception as e:
                if verbose:
                    print(f"  [跳过] {root}/{db.name}: {e}")
                continue
            try:
                found.extend(analyze_indexes(con, f"{root}/{db.name}"))
            finally:
                con.close()
    return found


def print_redundancy(found: list[dict]) -> None:
    print("\n--- ★D9 冗余索引自检（只出清单，不执行任何 DROP）")
    if not found:
        print("  未发现重复/前缀冗余索引。")
        return
    exact = [f for f in found if f["kind"] == "exact_duplicate"]
    pref = [f for f in found if f["kind"] == "prefix_redundant"]
    print(f"  列完全相同 {len(exact)} 组 / 严格前缀冗余 {len(pref)} 组"
          f"（可 DROP {sum(1 for f in found if f['droppable'])} 个）")
    for f in found:
        flag = "可删" if f["droppable"] else "★不可直接删"
        print(f"  [{flag}] {f['db']}::{f['table']}  {f['redundant_index']}{f['redundant_cols']}"
              f" ⊂ {f['kept_index']}{f['kept_cols']}  ({f['kind']})"
              + (f"  -> {f['sql']}" if f["sql"] else f"  ({f['note']})"))


def main() -> int:
    ap = argparse.ArgumentParser(description="补齐 bars.db 性能索引 + 冗余索引自检（默认演练）")
    ap.add_argument("--apply", action="store_true", help="真正建索引（默认只报告）")
    ap.add_argument("--no-analyze", action="store_true", help="跳过 ANALYZE")
    ap.add_argument("--no-redundancy", action="store_true", help="跳过冗余索引自检")
    ap.add_argument("--redundancy-json", default=None,
                    help="把冗余清单写成 JSON（交人工/Lead 执行 DROP；本脚本不会执行）")
    args = ap.parse_args()

    if not BARS.exists():
        print("[错误] 找不到 %s" % BARS)
        return 1
    du = shutil.disk_usage(str(CACHE.drive) + "\\")
    print("bars.db = %.1f MB；%s 剩余 %.1f GB" % (BARS.stat().st_size / 2**20,
                                              CACHE.drive, du.free / 2**30))

    # ★L1：演练一律只读；只有 --apply 才开读写连接
    # ★R377（守卫 test_db_framework_fixes 的 D9-b 实测红）：原来是**三元式**绑定 ——
    #   `sqlite3.connect(...) if args.apply else connect_ro(...)`，静态判据看不懂「演练分支是只读」，
    #   会把它读成「演练也在用读写连接」。改成**显式 if/else**：行为一字不变，但只读分支一目了然。
    if args.apply:
        con = sqlite3.connect(str(BARS), timeout=1800)   # 可写：建索引 + ANALYZE
    else:
        con = connect_ro(BARS)                            # ★演练一律只读（mode=ro）
    try:
        if not args.apply:
            print("（演练模式：只读连接 mode=ro，不写盘）")
        con.execute("PRAGMA busy_timeout=1800000")
        print("journal_mode =", con.execute("PRAGMA journal_mode").fetchone()[0])

        have = {r[1] for r in con.execute("PRAGMA index_list(daily_bar)")}
        print("现有索引：", sorted(have))
        show_plans(con, "当前")

        q = PLANS[0][1]
        secs, n = time_query(con, q)
        print(f"\n[基线] load_preclose_map 式查询：{secs:.2f}s / {n} 行")

        todo = [(nm, tb, cols, why) for nm, tb, cols, why in INDEXES if nm not in have]
        if not todo:
            print("\n所有性能索引均已存在，无需新建。")
        else:
            print("\n待建索引：")
            for nm, tb, cols, why in todo:
                print(f"  {nm}  ON {tb}({cols})   —— {why}")
        if todo and not args.apply:
            print("\n[演练] 未建索引。加 --apply 执行（回滚：DROP INDEX <名字>）。")

        if todo and args.apply:
            for nm, tb, cols, why in todo:
                print(f"\n[建索引] {nm} ON {tb}({cols}) …", flush=True)
                t0 = time.time()
                con.execute(f"CREATE INDEX IF NOT EXISTS {nm} ON {tb}({cols})")
                con.commit()
                print(f"  完成，用时 {time.time()-t0:.1f}s")
            if not args.no_analyze:
                print("\n[ANALYZE] 让查询规划器知道新索引的统计 …", flush=True)
                t0 = time.time()
                con.execute("ANALYZE")
                con.commit()
                print(f"  完成，用时 {time.time()-t0:.1f}s")
            show_plans(con, "建索引后")
            secs2, n2 = time_query(con, q)
            print(f"\n[复测] load_preclose_map 式查询：{secs2:.2f}s / {n2} 行"
                  f"（基线 {secs:.2f}s → 提速 {secs/max(secs2,1e-6):.0f}×）")
            print("bars.db = %.1f MB" % (BARS.stat().st_size / 2**20))
    finally:
        con.close()

    if not args.no_redundancy:
        # ★D9：自检跑在只读连接上；DROP 清单只打印/落盘，**绝不执行**
        found = scan_redundancy()
        print_redundancy(found)
        if args.redundancy_json:
            p = Path(args.redundancy_json)
            p.write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  清单已写: {p}")
        print("  ⚠ 以上 DROP 语句**不会**由本脚本执行：DROP INDEX 是写操作，"
              "27 GB 库还需额外空间与停机窗口，请人工/Lead 决定。")

    if args.apply:
        print("\n[完成] 回滚命令：DROP INDEX idx_daily_bar_adjust_date;")
    return 0


if __name__ == "__main__":
    sys.exit(main())

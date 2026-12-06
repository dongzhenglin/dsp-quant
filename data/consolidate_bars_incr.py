# -*- coding: utf-8 -*-
r"""data/consolidate_bars_incr.py — 把 bars_incr*.db 的增量行**合并进主库** bars.db（2026-12-01）

为什么需要
----------
`data/cache.py` 的双库绕行（2026-08-10）：主库 `bars.db` 被环境写保护时，`put_daily_batch`
自动改写 `bars_incr.db`（同 schema），读取侧 `DailyCache` 会把两库合并（增量优先）。
**但只有走 DailyCache 的消费者能看见**；直接对 `bars.db` 发 SQL 的模块（123 处引用）
看到的是**缺行**的主库。

2026-12-01 实测：`bars_incr.db` 里躺着 **124,532 行**（2026-10-08~2026-11-06 的
`adjust='none'` 全市场 122,161 行 + qfq 2,371 行），主库同窗口 `none` 每天只有 15~16 行
⇒ 主库"看起来"缺了 22 个交易日的不复权价。数据**没丢**，是**分库**了。

本脚本做一件事：把增量库的行 **INSERT OR IGNORE** 进主库（不覆盖主库已有行），
使主库成为单一口径真源；`bars_incr.db` **原样保留**（当回退点，不删）。

安全
----
· 只 INSERT OR IGNORE，主库已有键一律不动（实测重叠 13 行 / close 冲突 0）；
· 一个事务提交；结束 `wal_checkpoint(TRUNCATE)`（R719 纪律：不留陈旧 WAL）；
· `--dry-run` 只统计不写；幂等（再跑一遍 = 0 行插入）。

用法
----
    python data/consolidate_bars_incr.py --dry-run
    python data/consolidate_bars_incr.py
    python data/consolidate_bars_incr.py --fill-aux      # 再从同键 qfq 补 amount/turn/is_st
    python data/consolidate_bars_incr.py --json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
MAIN = CACHE_DIR / "bars.db"
KEYS = "d.code=m.code AND d.date=m.date AND d.adjust=m.adjust"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _inc_dbs() -> list:
    out = []
    fixed = CACHE_DIR / "bars_incr.db"
    if fixed.exists():
        out.append(fixed)
    for p in sorted(CACHE_DIR.glob("bars_incr_*.db")):
        try:
            if p.stat().st_size >= 100 * 1024:      # 与 cache._inc_paths 同判据
                out.append(p)
        except OSError:
            continue
    return out


def _stats(con, inc: Path) -> dict:
    con.execute("ATTACH DATABASE ? AS i", (str(inc),))
    try:
        total = con.execute("SELECT COUNT(*) FROM i.daily_bar").fetchone()[0]
        new = con.execute(
            f"SELECT COUNT(*) FROM i.daily_bar d LEFT JOIN daily_bar m ON {KEYS} "
            f"WHERE m.code IS NULL").fetchone()[0]
        overlap = total - new
        conflict = con.execute(
            f"SELECT COUNT(*) FROM i.daily_bar d JOIN daily_bar m ON {KEYS} "
            f"WHERE d.close IS NOT m.close").fetchone()[0]
        rng = con.execute("SELECT MIN(date),MAX(date) FROM i.daily_bar").fetchone()
        by_adj = con.execute("SELECT adjust,COUNT(*) FROM i.daily_bar GROUP BY adjust").fetchall()
        per_date = con.execute(
            "SELECT date,COUNT(*) FROM i.daily_bar WHERE adjust='none' GROUP BY date "
            "ORDER BY date").fetchall()
        return {"file": inc.name, "total": total, "new": new, "overlap": overlap,
                "close_conflict": conflict, "range": list(rng), "by_adjust": by_adj,
                "none_dates": len(per_date)}
    finally:
        con.execute("DETACH DATABASE i")


def fill_none_aux(con, start: str = "2026-10-08", end: str = "2026-11-06") -> dict:
    """把窗口内 `none` 行的 amount/turn/is_st 从**同键 qfq 行**补齐（NULL 才补）。

    为什么可以这样补：复权只改价格列，`volume`/`amount`/`turn` 本来就是**原始值**
    （`data/cache.py` 明确「close 随复权变而 volume/amount 是原始值」；`turn` 同）。
    实测这批 none 行是当年 `copy_qfq_to_none` 转存的，转存时 qfq 的 amount 尚为 NULL，
    后来 qfq 被 sina-hist 回填补上了 amount ⇒ 现在可无损回填。
    """
    before = con.execute(
        "SELECT SUM(amount IS NULL), SUM(turn IS NULL), SUM(is_st IS NULL) FROM daily_bar "
        "WHERE adjust='none' AND date BETWEEN ? AND ?", (start, end)).fetchone()
    con.execute("BEGIN IMMEDIATE")
    con.execute(
        "UPDATE daily_bar SET "
        " amount=COALESCE(amount,(SELECT q.amount FROM daily_bar q WHERE q.code=daily_bar.code "
        "   AND q.date=daily_bar.date AND q.adjust='qfq')), "
        " turn=COALESCE(turn,(SELECT q.turn FROM daily_bar q WHERE q.code=daily_bar.code "
        "   AND q.date=daily_bar.date AND q.adjust='qfq')), "
        " is_st=COALESCE(is_st,(SELECT q.is_st FROM daily_bar q WHERE q.code=daily_bar.code "
        "   AND q.date=daily_bar.date AND q.adjust='qfq')) "
        "WHERE adjust='none' AND date BETWEEN ? AND ? "
        "  AND (amount IS NULL OR turn IS NULL OR is_st IS NULL)", (start, end))
    n = con.total_changes
    con.commit()
    after = con.execute(
        "SELECT SUM(amount IS NULL), SUM(turn IS NULL), SUM(is_st IS NULL) FROM daily_bar "
        "WHERE adjust='none' AND date BETWEEN ? AND ?", (start, end)).fetchone()
    filled = sum(v or 0 for v in before) - sum(v or 0 for v in after)
    return {"before": before, "after": after, "changes": n, "filled_cells": filled}


def main() -> int:
    ap = argparse.ArgumentParser(description="把 bars_incr*.db 合并进主库 bars.db（幂等）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fill-aux", action="store_true",
                    help="把窗口 none 行的 amount/turn/is_st 从同键 qfq 行补齐（NULL 才补）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not MAIN.exists():
        log(f"[失败] 主库不存在: {MAIN}")
        return 1
    incs = _inc_dbs()
    if not incs:
        log("没有增量库，结束")
        return 0

    con = sqlite3.connect(str(MAIN), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    report = {"main": MAIN.name, "main_size_gb": round(MAIN.stat().st_size / 1e9, 2),
              "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "incr": [], "inserted": 0, "dry_run": bool(a.dry_run)}
    t0 = time.time()
    try:
        for inc in incs:
            st = _stats(con, inc)
            report["incr"].append(st)
            log(f"{inc.name}: 总 {st['total']} 行 / 待插入 {st['new']} / 重叠 {st['overlap']} "
                f"/ close 冲突 {st['close_conflict']} / none 日期 {st['none_dates']}")
            if a.dry_run or st["new"] <= 0:
                continue
            con.execute("ATTACH DATABASE ? AS i", (str(inc),))
            try:
                con.execute("BEGIN IMMEDIATE")
                cur = con.execute(
                    "INSERT OR IGNORE INTO daily_bar "
                    "(code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                    "SELECT code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source "
                    "FROM i.daily_bar")
                n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
                con.commit()
                report["inserted"] += n
                log(f"  插入 {n} 行（{time.time()-t0:.1f}s）")
            except Exception:
                con.rollback()
                raise
            finally:
                con.execute("DETACH DATABASE i")

        # 辅列补齐（amount/turn/is_st ← 同键 qfq；NULL 才补）
        if a.fill_aux and not a.dry_run:
            aux = fill_none_aux(con)
            report["fill_aux"] = aux
            log(f"辅列补齐：changes={aux['changes']} before={aux['before']} after={aux['after']}")

        # 校验：主库窗口覆盖
        if not a.dry_run and report["inserted"]:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            rows = con.execute(
                "SELECT date,COUNT(*) FROM daily_bar WHERE adjust='none' "
                "AND date BETWEEN '2026-10-08' AND '2026-11-06' GROUP BY date ORDER BY date").fetchall()
            report["post_none_window"] = rows
            log("主库窗口校验：" + ", ".join(f"{d}:{n}" for d, n in rows[:5]) + " ...")
            # bar_meta 刷新（none）：按 code 重算 start/end/rows（put_daily_batch 不维护 meta）
            codes = [r[0] for r in con.execute(
                "SELECT DISTINCT code FROM daily_bar WHERE adjust='none' "
                "AND date BETWEEN '2026-10-08' AND '2026-11-06'")]
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            con.executemany(
                "UPDATE bar_meta SET "
                "start_date=(SELECT MIN(date) FROM daily_bar WHERE code=? AND adjust='none'), "
                "end_date=(SELECT MAX(date) FROM daily_bar WHERE code=? AND adjust='none'), "
                "rows=(SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust='none'), "
                "updated_at=? WHERE code=? AND adjust='none'",
                [(c, c, c, ts, c) for c in codes])
            con.commit()
            report["meta_codes"] = len(codes)
            log(f"bar_meta(none) 刷新 {len(codes)} 只")
        if a.dry_run:
            log("dry-run：未写库")
    finally:
        con.close()

    report["elapsed_s"] = round(time.time() - t0, 1)
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    log(f"完成：插入 {report['inserted']} 行 / {report['elapsed_s']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

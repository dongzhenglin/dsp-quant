#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tools/fill_nulls.py — 用**本地已有数据**补全可推导的空值（不联网）。

## 设计原则

1. **只做能证明的推导**：每一条 fill 都有明确的数据来源与公式，不做"猜值"；
2. 默认 dry-run：先打印"能补多少行"，加 `--apply` 才写库；
3. 单事务：失败整体回滚，不留半补状态；
4. 不覆盖已有值：所有 UPDATE 都带 `WHERE col IS NULL`；
5. 补完自动复核（`--verify` 默认开）。

## 三个任务（实测 2026-11-27）

| 任务 | 来源 | 公式 | 可补行数 |
|---|---|---|---|
| `daily_bar_valuation` | `valuation.db::valuation_daily` | `daily_bar.turn = valuation.turn`、`is_st = valuation.is_st`（按 date+code 对齐） | turn 4,235,083 / is_st 4,228,617 |
| `valuation_derived_pe` | `valuation.db::valuation_daily` | `pe_ttm_derived = valuation.pe_ttm` | 1,587,908 |
| `holders_unchanged` | 同表语义 | `hold_change='不变'` ⇒ 持股数变化率为 0（`新进` 不补：无上期基数，属真实的"未定义"） | 1,062,638 |

## 为什么这些能补、那 1.3 亿个不能补

- 能补的都是**同库已有事实的投影**（换手率/PE 在 valuation 表里就有），补的是"没同步过来的列"；
- `minute_1m.amount`（1.27 亿）**不能补**：数据源是"分时"（只有价格+成交量），
  `data/fetch_minute_mootdx.py` 第 142 行写死 `"amount": None`，属**口径边界**，补出来就是编造；
- `moneyflow_daily.small_net/mid_net/large_net`（各 1491 万）**不能本地补**：需要重新向东财取数；
- `option_bars` 的 OHLC/IV、`mf_stock_daily.l1/l2`（行业分类）同属"要么重下、要么靠映射猜"，本工具不碰。

## 用法

    <py> -B -X utf8 tools/fill_nulls.py --task all              # 预演（只报数）
    <py> -B -X utf8 tools/fill_nulls.py --task all --apply      # 真写
    <py> -B -X utf8 tools/fill_nulls.py --task daily_bar_valuation --limit 100000 --apply   # 小批试跑
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"

TASKS = {
    "daily_bar_valuation": {
        "db": CACHE / "bars.db",
        "attach": {"v": CACHE / "valuation.db"},
        "count": "SELECT COUNT(*) FROM daily_bar b JOIN v.valuation_daily x "
                 "ON b.date=x.date AND b.code=x.code WHERE b.turn IS NULL AND x.turn IS NOT NULL",
        "sql": [
            "UPDATE daily_bar SET turn = (SELECT x.turn FROM v.valuation_daily x "
            "WHERE x.date=daily_bar.date AND x.code=daily_bar.code) "
            "WHERE turn IS NULL AND EXISTS (SELECT 1 FROM v.valuation_daily x "
            "WHERE x.date=daily_bar.date AND x.code=daily_bar.code AND x.turn IS NOT NULL)",
            "UPDATE daily_bar SET is_st = (SELECT x.is_st FROM v.valuation_daily x "
            "WHERE x.date=daily_bar.date AND x.code=daily_bar.code) "
            "WHERE is_st IS NULL AND EXISTS (SELECT 1 FROM v.valuation_daily x "
            "WHERE x.date=daily_bar.date AND x.code=daily_bar.code AND x.is_st IS NOT NULL)",
        ],
        "verify": ["SELECT COUNT(*) FROM daily_bar WHERE turn IS NULL",
                   "SELECT COUNT(*) FROM daily_bar WHERE is_st IS NULL"],
    },
    "valuation_derived_pe": {
        "db": CACHE / "valuation_derived.db",
        "attach": {"v": CACHE / "valuation.db"},
        "count": "SELECT COUNT(*) FROM valuation_derived d JOIN v.valuation_daily x "
                 "ON d.date=x.date AND d.code=x.code "
                 "WHERE d.pe_ttm_derived IS NULL AND x.pe_ttm IS NOT NULL",
        "sql": [
            "UPDATE valuation_derived SET pe_ttm_derived = (SELECT x.pe_ttm FROM v.valuation_daily x "
            "WHERE x.date=valuation_derived.date AND x.code=valuation_derived.code) "
            "WHERE pe_ttm_derived IS NULL AND EXISTS (SELECT 1 FROM v.valuation_daily x "
            "WHERE x.date=valuation_derived.date AND x.code=valuation_derived.code AND x.pe_ttm IS NOT NULL)",
        ],
        "verify": ["SELECT COUNT(*) FROM valuation_derived WHERE pe_ttm_derived IS NULL"],
    },
    "holders_unchanged": {
        "db": CACHE / "holders.db",
        "attach": {},
        "count": "SELECT COUNT(*) FROM free_holders WHERE change_ratio IS NULL AND hold_change='不变'",
        "sql": ["UPDATE free_holders SET change_ratio = 0.0 "
                "WHERE change_ratio IS NULL AND hold_change='不变'"],
        "verify": ["SELECT COUNT(*) FROM free_holders WHERE change_ratio IS NULL"],
    },
    # ★东财口径恒等式：main_net(主力净流入) = xlarge_net(超大单) + large_net(大单)
    #   实测 96,786 行三者齐备的样本 100% 成立（例：2026-06-04 600761 main=2,932,970 = 1,810,811 + 1,122,159）
    #   ⇒ large_net 可由已有两列直接算出，不需要重新下载 1,491 万行。
    #   small_net / mid_net 无法拆（只知道 small+mid = -main_net，拆不开），必须重下。
    "moneyflow_large_net": {
        "db": CACHE / "moneyflow.db",
        "attach": {},
        "count": "SELECT COUNT(*) FROM moneyflow_daily "
                 "WHERE large_net IS NULL AND main_net IS NOT NULL AND xlarge_net IS NOT NULL",
        "sql": ["UPDATE moneyflow_daily SET large_net = main_net - xlarge_net "
                "WHERE large_net IS NULL AND main_net IS NOT NULL AND xlarge_net IS NOT NULL"],
        "verify": ["SELECT COUNT(*) FROM moneyflow_daily WHERE large_net IS NULL"],
    },
}


def run_task(name: str, spec: dict, apply: bool, limit: int = 0) -> dict:
    db: Path = spec["db"]
    t0 = time.time()
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=rw" if apply else f"file:{db.as_posix()}?mode=ro",
                          uri=True, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    for alias, path in spec["attach"].items():
        con.execute(f"ATTACH DATABASE 'file:{path.as_posix()}?mode=ro' AS {alias}")

    matchable = con.execute(spec["count"]).fetchone()[0]
    before = [con.execute(q).fetchone()[0] for q in spec["verify"]]
    out = {"task": name, "matchable": matchable, "before": before, "applied": 0, "elapsed": 0.0}

    if apply and matchable:
        codes = [s + (f" LIMIT {limit}" if limit else "") for s in spec["sql"]]
        try:
            con.execute("BEGIN IMMEDIATE")
            changed = 0
            for sql in codes:
                con.execute(sql)
                changed += con.execute("SELECT changes()").fetchone()[0]
            con.execute("COMMIT")
            out["applied"] = changed
        except sqlite3.Error as e:
            con.execute("ROLLBACK")
            out["error"] = str(e)[:200]
            con.close()
            return out

    out["after"] = [con.execute(q).fetchone()[0] for q in spec["verify"]]
    out["elapsed"] = round(time.time() - t0, 1)
    con.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="本地可推导空值补全（默认 dry-run）")
    ap.add_argument("--task", default="all", choices=["all", *TASKS])
    ap.add_argument("--apply", action="store_true", help="真写库（默认只报数）")
    ap.add_argument("--limit", type=int, default=0, help="每步最多改多少行（试跑用）")
    args = ap.parse_args(argv)

    names = list(TASKS) if args.task == "all" else [args.task]
    print(f"{'APPLY' if args.apply else 'DRY-RUN'}  " + ", ".join(names) + "\n")
    rc = 0
    for n in names:
        r = run_task(n, TASKS[n], args.apply, args.limit)
        tag = "写入" if args.apply else "可补"
        print(f"[{n}] {tag} {r['matchable']:,} 行 | 前 {r['before']} → 后 {r['after']} | {r['elapsed']}s"
              + (f" | 实际更新 {r['applied']:,}" if args.apply else ""))
        if r.get("error"):
            print(f"   ⚠ {r['error']}")
            rc = 1
    if not args.apply:
        print("\n（未写库；确认无误后加 --apply）")
    return rc


if __name__ == "__main__":
    sys.exit(main())

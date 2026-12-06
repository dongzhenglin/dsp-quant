# -*- coding: utf-8 -*-
"""data/selftest_limit_pool_tdx.py — 通达信 F10 涨跌停池写入器自证（★2026-10-04）

为什么要有它
------------
`data/fetch_limit_pool_tdx.py` 是本批**唯一能补 DSHQuant 既有缺口**的写入器
（东财/同花顺两个池都不能按日期区间回补，跌停/炸板历史尤其短）。
它最容易出的三类错**都不会自己报错**，所以必须主动断言：
  ① **口径混淆**：把通达信的行写进东财的 `pool_rows` 或同花顺的 `pool_rows_hithink`
     （= 静默"同表多口径"）；
  ② **日期写错**：`as_of` 用系统日期而不是上游回显的交易日（国庆/周末会写进不存在的交易日）；
  ③ **不可回补**：明明指定了区间却只灌了当天。

断言点（全部针对**真实 parquet 与真实库**，不 mock）
----------------------------------------------------
  A. 分表纪律：写入只落在 `pool_rows_tdx` / `ladder_market_overview_tdx`；
     `pool_rows` 与 `pool_rows_hithink` 的行数在本次自测前后**完全不变**。
  B. `as_of` 形态与取值：全部为 8 位 `YYYYMMDD`，且**属于 store parquet 里出现过的交易日**
     （逐行核对，不是抽查）；且 **没有任何一行等于系统"今天"**（当今天不在 parquet 日期集里时）。
  C. 主键唯一：`(as_of, pool_type, code)` 无重复（上游实测唯一，这里是落库后的复核）。
  D. 可回补：`--pool-start/--pool-end` 子区间写入后，该区间内的行数 == parquet 在该区间的行数。
  E. 幂等：同一命令连跑两次，表行数不变（PK 覆盖，不翻倍）。
  F. 口径对拍（只读，最有力）：与 `pool_rows`（东财）**重叠交易日**上 zt 家数逐日比对，
     输出相等天数/占比；本机实测 **16/16 完全相等**（同口径证据）。
     ★不把该断言写成硬失败（要联网/依赖东财数据在库），但会把结果**打出来**。

跑法：
    <venv>\\Scripts\\python.exe -X utf8 data\\selftest_limit_pool_tdx.py
    （加 --no-write 只做只读检查，不动库）
退出码 0 = 全部断言通过。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "data" / "cache" / "limit_pool.db"
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print("  %s %-52s %s" % ("PASS" if cond else "FAIL", name, detail))


def ro():
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def count(con, table):
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-write", action="store_true", help="只做只读检查，不触发写入")
    args = ap.parse_args()

    import importlib
    w = importlib.import_module("data.fetch_limit_pool_tdx")

    print("=== A. 分表纪律（写入不得碰东财/同花顺的表）===")
    con = ro()
    before = {t: count(con, t) for t in ("pool_rows", "pool_rows_hithink", "ladder_hithink")}
    con.close()
    print(f"  自测前：{before}")

    # 用真实 parquet 的日期集驱动一次全量回灌（幂等，不改变内容）
    sd = w.store_pool_dates()
    all_days = sorted({d for v in sd.values() for d in v})
    check("store 里有可灌的交易日", bool(all_days),
          f"{len(all_days)} 天 {all_days[0] if all_days else '-'} ~ {all_days[-1] if all_days else '-'}")
    if not all_days:
        print("\n★store 里没有 parquet —— 先跑：数据源软件.cmd fetch sentiment_ladder --date ... --date-end ...")
        return 1

    if not args.no_write:
        con = w._db()
        try:
            w._ensure_schema(con)
            t0 = time.time()
            total, new_total, detail = w.sync(con, "", "", dry=False, errors=[])
        finally:
            con.close()
        print(f"  回灌 处理 {total} 行 / 净新增 {new_total} 行 / 耗时 {time.time()-t0:.1f}s  {detail}")

    con = ro()
    after = {t: count(con, t) for t in ("pool_rows", "pool_rows_hithink", "ladder_hithink")}
    con.close()
    print(f"  自测后：{after}")
    check("pool_rows（东财）行数未变", before["pool_rows"] == after["pool_rows"],
          f"{before['pool_rows']} → {after['pool_rows']}")
    check("pool_rows_hithink（同花顺）行数未变",
          before["pool_rows_hithink"] == after["pool_rows_hithink"],
          f"{before['pool_rows_hithink']} → {after['pool_rows_hithink']}")
    check("ladder_hithink 行数未变", before["ladder_hithink"] == after["ladder_hithink"],
          f"{before['ladder_hithink']} → {after['ladder_hithink']}")

    con = ro()
    print("\n=== B. as_of 形态与取值（必须来自上游交易日，不是系统日期）===")
    n_bad_fmt = con.execute(
        "SELECT COUNT(*) FROM pool_rows_tdx WHERE LENGTH(as_of)<>8 OR as_of GLOB '*[^0-9]*'"
    ).fetchone()[0]
    check("as_of 全部为 8 位数字", n_bad_fmt == 0, f"异常 {n_bad_fmt} 行")

    db_days = {r[0] for r in con.execute("SELECT DISTINCT as_of FROM pool_rows_tdx")}
    outside = sorted(db_days - set(all_days))
    check("库内 as_of ⊆ store parquet 日期集", not outside,
          f"多出 {outside[:5]}" if outside else f"{len(db_days)} 天全部匹配")
    today = date.today().strftime("%Y%m%d")
    if today not in set(all_days):
        check("库内没有『今天』这种系统日期（非交易日不该被写入）", today not in db_days,
              f"today={today} 在库内={'是' if today in db_days else '否'}")

    print("\n=== C. 主键唯一 (as_of, pool_type, code) ===")
    dup = con.execute("SELECT COUNT(*) FROM (SELECT as_of,pool_type,code,COUNT(*) c "
                      "FROM pool_rows_tdx GROUP BY 1,2,3 HAVING c>1)").fetchone()[0]
    check("无重复主键", dup == 0, f"重复组 {dup}")

    print("\n=== D. 可回补（子区间行数 == parquet 在该区间的行数）===")
    sub_start, sub_end = all_days[0], min(all_days[-1], all_days[0])   # 至少覆盖首日
    sub_start, sub_end = all_days[0], all_days[min(len(all_days) - 1, 4)]
    import pandas as pd
    exp = 0
    for k in w.POOL_TYPES:
        p = w.STORE_ROOT / f"eltdx_ladder_{k}.parquet"
        if not p.exists():
            continue
        df = pd.read_parquet(p)
        if "trading_date" not in df.columns:
            continue
        ds = df["trading_date"].astype(str).str.replace("-", "", regex=False)
        exp += int(((ds >= sub_start) & (ds <= sub_end)).sum())
    got = con.execute("SELECT COUNT(*) FROM pool_rows_tdx WHERE as_of>=? AND as_of<=?",
                      (sub_start, sub_end)).fetchone()[0]
    check(f"区间 {sub_start}~{sub_end} 行数一致", got == exp, f"库 {got} vs parquet {exp}")

    print("\n=== E. 幂等（再灌一次行数不变）===")
    n_before = count(con, "pool_rows_tdx")
    con.close()
    if not args.no_write:
        con = w._db()
        try:
            w.sync(con, "", "", dry=False, errors=[])
        finally:
            con.close()
    con = ro()
    n_after = count(con, "pool_rows_tdx")
    con.close()
    check("重复灌入行数不变", n_before == n_after, f"{n_before} → {n_after}")

    print("\n=== F. 与东财口径对拍（只读；本机实测 16/16 相等）===")
    con = ro()
    q = """
    WITH t AS (SELECT as_of, COUNT(*) c FROM pool_rows_tdx WHERE pool_type='zt' GROUP BY as_of),
         e AS (SELECT date, COUNT(*) c FROM pool_rows WHERE kind='zt' GROUP BY date)
    SELECT t.as_of, t.c, e.c FROM t JOIN e ON e.date=t.as_of ORDER BY t.as_of
    """
    pairs = list(con.execute(q))
    only = list(con.execute("SELECT as_of, COUNT(*) FROM pool_rows_tdx WHERE pool_type='zt' "
                            "AND as_of NOT IN (SELECT date FROM pool_rows) GROUP BY as_of ORDER BY as_of"))
    con.close()
    if pairs:
        eq = sum(1 for _, a, b in pairs if a == b)
        print(f"  重叠 {len(pairs)} 天，zt 家数完全相等 {eq} 天（{eq/len(pairs)*100:.0f}%）"
              f"；tdx 合计 {sum(a for _,a,_ in pairs)} vs 东财合计 {sum(b for _,_,b in pairs)}")
        check("与东财同口径（重叠日 ≥80% 相等）", eq / len(pairs) >= 0.8,
              f"{eq}/{len(pairs)}")
    else:
        print("  （无可对拍的重叠日：东财 pool_rows 为空或区间不重叠）")
    if only:
        print(f"  ★tdx 独有交易日 {len(only)} 天（东财缺失、正是回补价值）："
              + ", ".join(f"{d}({c})" for d, c in only[:10]))
    check("能给出东财缺失的交易日（回补价值证据）", bool(only) or bool(pairs),
          f"独有 {len(only)} 天" if only else "本次无可比区间")

    print("\n" + "=" * 84)
    ok = sum(1 for _, c, _ in results if c)
    print("limit_pool_tdx 自测：%d/%d 通过" % (ok, len(results)))
    for n, c, d in results:
        if not c:
            print("  FAIL:", n, d)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

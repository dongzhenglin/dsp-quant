# -*- coding: utf-8 -*-
"""scripts/resource_to_akshare.py  把 source='baostock' 的代码整只改源到 AkShare

动机：Baostock 被风控拉黑后，那 65 只 baostock 票的 2010-2018 段无法补齐。
      由于「一票一源」铁律禁止混源，就把这些票**整只重取**为 akshare  删掉旧行与
      bar_meta 记录（否则 covers 判定会跳过取数），再用 AkShare 从 2010 起重新拉一遍。
      ★R15：删除范围是**该 code 的全部 adjust 行**（不只 qfq）+ 主库与增量库，
        旧写法只删 qfq 会留下 `adjust='none'` 的 baostock 行 → 改源后仍然混源。

安全：busy_timeout=60s + 事务极短，与正在运行的 bulk_loader_akshare 并发写不冲突。
用法：python scripts/resource_to_akshare.py [--since 2010-01-01]
"""
import argparse, sqlite3, sys, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import DailyCache
from data.fetcher_akshare import ensure_daily


def _db_paths(cache) -> list:
    """要清理的库：主库 + 增量库（bars_incr.db，读取时与主库合并 → 只清主库会留旧源残留）"""
    paths = [str(cache.db_path)]
    inc = getattr(cache, "inc_path", None)
    if inc is not None and Path(inc).exists():
        paths.append(str(inc))
    return paths


def _purge(con, code) -> None:
    """整只清空该票的旧源残留。
    ★R15 修复：旧写法只删 `adjust='qfq'`，若该票还有 `adjust='none'` 的 baostock 行就会残留 →
      改源后同 code 混源（正是 validate_bars_consistency.py 第 5b 节判定的"混源"）。
      「整只重取」的正确做法 = 删除该 code 的**全部 adjust** 行 + 全部 bar_meta（否则 covers 判定会跳过取数）。"""
    with con:
        con.execute("delete from daily_bar where code=?", (code,))
        con.execute("delete from bar_meta where code=?", (code,))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2010-01-01")
    args = ap.parse_args()
    cache = DailyCache()
    db_paths = _db_paths(cache)
    db = db_paths[0]
    con = sqlite3.connect(db, timeout=60)
    con.execute("pragma busy_timeout=60000")
    codes = [r[0] for r in con.execute(
        "select distinct code from daily_bar where source='baostock' order by code").fetchall()]
    con.close()
    print(f"[改源] 待处理 {len(codes)} 只（baostock  akshare），起点 {args.since}", flush=True)
    if not codes:
        print("[改源] 无需处理"); return 0

    ok = fail = 0
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        try:
            for _p in db_paths:
                _con = sqlite3.connect(_p, timeout=60)
                _con.execute("pragma busy_timeout=60000")
                try:
                    _purge(_con, code)          # 主库 + 增量库一并清（含非 qfq 行）
                finally:
                    _con.close()
            df = ensure_daily(code, args.since, None, "qfq", cache=cache, retries=2)
            n = 0 if df is None else len(df)
            if n <= 0:
                fail += 1
                print(f"  [{i}/{len(codes)}] {code} 空", flush=True)
            else:
                ok += 1
                if i % 10 == 0 or i == len(codes):
                    el = time.time() - t0
                    print(f"  [{i}/{len(codes)}] {code} -> {n} 行  ({el:.0f}s, {i/el:.2f} 只/s)", flush=True)
        except Exception as e:
            fail += 1
            print(f"  [{i}/{len(codes)}] {code} FAIL {type(e).__name__}: {str(e)[:90]}", flush=True)
            time.sleep(2)
    print(f"[改源] 完成：成功 {ok} / 失败 {fail}，耗时 {(time.time()-t0)/60:.1f} 分钟", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

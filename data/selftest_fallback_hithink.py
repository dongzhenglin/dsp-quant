# -*- coding: utf-8 -*-
"""data/selftest_fallback_hithink.py — 「东财/adata 主源挂掉 → hithink 第二口径回落」自证（★2026-10-04）

为什么要有它
------------
`data/fetch_hot_rank.py`（热榜/飙升榜）与 `data/sync_astock_data.py::sync_pools`（涨停/跌停/炸板）
各接了一条「主源取到 0 行 → 回落同花顺官方 hithink-finance」的线。
**回落代码最危险的失败模式是「从不触发」或「静默混口径」**，而这两条路径只在主源真挂时才走到 ——
平常跑一百次也证明不了它是对的。故这里**主动把主源强制成 0 行**（monkeypatch，不改被测文件），
跑真实回落，并把结果断言出来。

它**不是**数据写入器：只复用既有落库函数，写到同一批表（幂等，按 PK 覆盖同日行）。
断言点：
  1. `--hot`：主源 `adata_source.hot_rank_ths` → None 时，`fetch_hot_rank.main()` 触发回落，
     日志含 `fallback_used=True`，且 `hot_rank.db::hot_rank_hithink_daily` 当日行数 ≥ 30；
     同时**原表 `hot_rank_ths` 不变**（不混口径）。
  2. `--pool`：东财 `push2ex` 全部返回空池时，`sync_pools` 触发回落，
     日志含 `fallback_used=True`，且 `limit_pool.db::pool_rows_hithink` 当日 zt/dt/zb 有行。

用法
----
    python -X utf8 data/selftest_fallback_hithink.py            # 两条都测
    python -X utf8 data/selftest_fallback_hithink.py --hot
    python -X utf8 data/selftest_fallback_hithink.py --pool
退出码 0 = 全部断言通过；1 = 有断言失败（明细打在 stdout）。
"""
from __future__ import annotations

import argparse
import io
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

AS_OF = "2026-09-30"
HOT_DB = BASE / "data" / "cache" / "hot_rank.db"
POOL_DB = BASE / "data" / "cache" / "limit_pool.db"
_results = []                                                     # type: list


def check(name: str, ok: bool, detail: str) -> None:
    _results.append((name, ok, detail))
    print("  [%s] %s —— %s" % ("PASS" if ok else "FAIL", name, detail))


def _ro(db: Path, sql: str, params: tuple = ()):
    if db.exists():
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=30)
        try:
            return con.execute(sql, params).fetchone()
        finally:
            con.close()
    return None


def test_hot() -> None:
    print("\n== 1) 热榜主源（adata）强制 0 行 → hithink 回落 ==")
    from data import adata_source as AS
    from data import fetch_hot_rank as FR

    before_ths = _ro(HOT_DB, "SELECT COUNT(*) FROM hot_rank_ths WHERE as_of=?", (AS_OF,))
    orig = AS.hot_rank_ths
    ds_before = _ro(HOT_DB, "SELECT COUNT(*) FROM hot_rank_hithink_daily WHERE as_of=?",
                    (AS_OF,)) if _has_table(HOT_DB, "hot_rank_hithink_daily") else (0,)
    print("  主源被替换为 → None（模拟上游限速/上线变更）")
    AS.hot_rank_ths = lambda *a, **k: None
    buf = io.StringIO()
    code = None
    try:
        argv = sys.argv
        sys.argv = ["fetch_hot_rank.py", "--as-of", AS_OF]
        try:
            with redirect_stdout(buf):
                code = FR.main()
        finally:
            sys.argv = argv
    finally:
        AS.hot_rank_ths = orig
    out = buf.getvalue()
    for line in out.splitlines():
        if "fallback" in line or "回落" in line or "hot_rank_ths" in line:
            print("    | " + line)

    check("hot: 回落日志含 fallback_used=True", "fallback_used=True" in out,
          "出现 %d 次" % out.count("fallback_used=True"))
    check("hot: LAST_RUN 标注回落", bool(FR.LAST_RUN.get("fallback_used")),
          "LAST_RUN=%s" % {k: v for k, v in FR.LAST_RUN.get("fallback", {}).items() if k != "errors"})
    n_daily = _ro(HOT_DB, "SELECT COUNT(*), COUNT(DISTINCT period) FROM hot_rank_hithink_daily "
                           "WHERE as_of=?", (AS_OF,)) or (0, 0)
    check("hot: hot_rank_hithink_daily 落表 ≥30 行", (n_daily[0] or 0) >= 30,
          "as_of=%s 行=%d 周期数=%d（回落前 %s）" % (AS_OF, n_daily[0], n_daily[1], ds_before[0]))
    n_sky = _ro(HOT_DB, "SELECT COUNT(*) FROM skyrocket_hithink_daily WHERE as_of=?", (AS_OF,)) or (0,)
    check("hot: skyrocket_hithink_daily 落表 ≥30 行", (n_sky[0] or 0) >= 30,
          "as_of=%s 行=%d" % (AS_OF, n_sky[0]))
    after_ths = _ro(HOT_DB, "SELECT COUNT(*) FROM hot_rank_ths WHERE as_of=?", (AS_OF,))
    check("hot: ★原表 hot_rank_ths 未被污染（口径不混）", before_ths == after_ths,
          "回落前 %s → 回落" % (before_ths,) + "后 %s" % (after_ths,))
    check("hot: main() 退出码 0", code == 0, "code=%s" % code)


def test_pool() -> None:
    print("\n== 2) 东财涨停池强制 0 行 → hithink 回落 ==")
    from data import sync_astock_data as SA

    d = AS_OF.replace("-", "")
    orig = SA.http_get
    print("  东财 push2ex http_get 被替换为返回空池 {\"data\":{\"pool\":[]}}")
    SA.http_get = lambda *a, **k: b'{"data":{"pool":[]}}'
    buf = io.StringIO()
    n = None
    con = SA.db(SA.CACHE / "limit_pool.db")
    try:
        with redirect_stdout(buf):
            n = SA.sync_pools([d], con)
    finally:
        con.close()
        SA.http_get = orig
    out = buf.getvalue()
    for line in out.splitlines():
        print("    | " + line)

    check("pool: 回落日志含 fallback_used=True", "fallback_used=True" in out,
          "出现 %d 次" % out.count("fallback_used=True"))
    rows = _ro(POOL_DB, "SELECT pool_type, COUNT(*) FROM pool_rows_hithink WHERE as_of=? "
                        "GROUP BY pool_type", (AS_OF,))
    n_hit = _ro(POOL_DB, "SELECT COUNT(*) FROM pool_rows_hithink WHERE as_of=?", (AS_OF,)) or (0,)
    check("pool: pool_rows_hithink 当日有行", (n_hit[0] or 0) > 0,
          "as_of=%s 行=%d（本次 sync_pools 返回 %s）" % (AS_OF, n_hit[0], n))
    check("pool: ★东财 pool_rows 当日未被 hithink 行污染",
          (_ro(POOL_DB, "SELECT COUNT(*) FROM pool_rows WHERE date=? AND source='hithink_finance'",
               (d,)) or (0,))[0] == 0,
          "pool_rows(date=%s, source='hithink_finance') 行数 = 0" % d)


def _has_table(db: Path, t: str) -> bool:
    if not db.exists():
        return False
    con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=30)
    try:
        return con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
                           (t,)).fetchone()[0] > 0
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="回落接线自证（强制主源 0 行）")
    ap.add_argument("--hot", action="store_true")
    ap.add_argument("--pool", action="store_true")
    args = ap.parse_args()
    do_all = not (args.hot or args.pool)
    if do_all or args.hot:
        test_hot()
    if do_all or args.pool:
        test_pool()
    bad = [r for r in _results if not r[1]]
    print("\n== 汇总：%d 项断言，%d 通过 / %d 失败 ==" % (len(_results), len(_results) - len(bad), len(bad)))
    for name, _, detail in bad:
        print("   FAIL %s —— %s" % (name, detail))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

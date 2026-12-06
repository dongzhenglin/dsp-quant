# -*- coding: utf-8 -*-
"""validation/test_downloader_fixes_B.py — B 组下载器缺陷修复的回归测试 ★2026-10-04

覆盖（每条对应 `D:\\DEEPSEEK\\_verify\\audit_reports\\dshquant_downloaders.md` 的一个条目）：

| 项 | 缺陷 | 本文件断言 |
|---|---|---|
| B1 | `fetch_index_valuation.py:237` 系统日期当 as_of | 默认 as_of = 交易日历的最近已收盘交易日（**不是**系统日期）；`--date` 非交易日 → 拒绝且退出码 2；生产库零写入 |
| B2 | `fetch_consensus_snap.py:33` 同上 | 同上（含 `20261004` 周日） |
| B3 | `fetch_block_trade.py:265` `days[0]` IndexError | 注入"无缺口"场景断言不再抛 IndexError（用 `_trading_days` 返回空模拟 2026-10-01~08 长假窗口） |
| B4 | `fetch_cls_market.py:201` PK 闸按位置取列 | 按**列名**判空：`rank`/`plate_name` 为空**不得**丢合法行；真 PK 列 (`plate_code`/`secu_code`) 为空**必须**拦下 |
| B5 | `fetch_tick_astock.py:147` `0.0`/`0` 造数 + dry-run 建表 | `build_rows` 里 5 个上游未给字段全为 `None`；`--dry-run` 不建库/不改 schema |
| B6 | `cache.py:275,336` + `fetcher_baostock.py:124` `is_st` 缺失写 0 | 缺失 → NULL（未知）；非空不可识别 → 抛错；**"ST 过滤在缺失时不会静默放行"** 的显式断言 |

运行（**不写生产库**：库全部建在临时目录）：
    D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_downloader_fixes_B.py
退出码 0 = 全绿；非 0 = 有用例失败（打印 FAIL 明细）。
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

FAILS: list = []
PASSES: list = []


def check(cond, label: str, detail: str = "") -> None:
    (PASSES if cond else FAILS).append(label + (("  | " + detail) if detail else ""))
    print(("  PASS " if cond else "  FAIL ") + label + (("  | " + detail) if detail else ""))


def section(t: str) -> None:
    print("\n=== " + t + " ===")


# --------------------------------------------------------------------------
# B1 / B2：as_of 由交易日历派生 + 非交易日拒绝落库
# --------------------------------------------------------------------------
def test_b1_index_valuation():
    section("B1 fetch_index_valuation — as_of 走交易日历，非交易日拒绝落库")
    import data.fetch_index_valuation as M

    # 1) 日历闸：2026-10-04（周日·国庆）必须判非交易日；2026-09-30 必须判交易日
    check(M._assert_trading_day("2026-10-04") is False, "B1 _assert_trading_day('2026-10-04') == False")
    check(M._assert_trading_day("2026-01-17") is False, "B1 _assert_trading_day('2026-01-17') == False（周六）")
    check(M._assert_trading_day("2026-09-30") is True, "B1 _assert_trading_day('2026-09-30') == True（交易日）")

    # 2) `--date` 非交易日 → 拒绝 + 退出码 2，且 **insert 从未被调用**（生产库零写入）
    calls = {"insert": 0}
    orig = (M.fetch_snapshot, M.insert, M.status)
    M.fetch_snapshot = lambda: [{"index_code": "000300", "pe": 1.0, "pe_percentile": 50.0,
                                 "pb": 1.0, "roe": 10.0, "dividend_yield": 2.0, "valuation": "正常"}]
    M.insert = lambda rows, day, source=M.SOURCE: calls.__setitem__("insert", calls["insert"] + 1) or len(rows)
    M.status = lambda: None
    argv = sys.argv
    try:
        sys.argv = ["fetch_index_valuation.py", "--date", "2026-10-04"]
        rc = M.main()
        check(M._REJECTED_NONTRADING["flag"] is True, "B1 非交易日置 _REJECTED_NONTRADING（→ 退出码 2）")
        check(calls["insert"] == 0, "B1 非交易日 **没有** 调用 insert（零落库）")
        check(rc == 0, "B1 拒绝分支 main() 返回 0（退出码由入口置 2）")

        # 3) 默认路径（不传 --date）→ as_of = 最近已收盘交易日，**不是**系统日期
        M._REJECTED_NONTRADING["flag"] = False
        got = {}
        M.insert = lambda rows, day, source=M.SOURCE: got.update(day=day) or len(rows)
        sys.argv = ["fetch_index_valuation.py"]
        M.main()
        from data.cnequity_source import latest_closed_trade_date
        expected = latest_closed_trade_date()
        sysdate = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
        check(got.get("day") == expected, "B1 默认 as_of == latest_closed_trade_date()",
              f"got={got.get('day')} expected={expected}")
        check(got.get("day") != sysdate or sysdate == expected,
              "B1 默认 as_of ≠ 系统日期（当系统日不是交易日时）",
              f"sysdate={sysdate} as_of={got.get('day')}")
    finally:
        sys.argv = argv
        M.fetch_snapshot, M.insert, M.status = orig
        M._REJECTED_NONTRADING["flag"] = False


def test_b2_consensus_snap():
    section("B2 fetch_consensus_snap — snap_date 走交易日历，非交易日拒绝落库")
    import data.fetch_consensus_snap as M

    check(M._assert_trading_day("20261004") is False, "B2 _assert_trading_day('20261004') == False（周日）")
    check(M._assert_trading_day("20260912") is False, "B2 _assert_trading_day('20260912') == False（周六）")
    check(M._assert_trading_day("20260914") is True, "B2 _assert_trading_day('20260914') == True（周一）")

    # 非交易日 → 在**任何 DB 连接之前**拒绝（DB 指向不存在的临时路径都不该被创建）
    tmp = Path(tempfile.mkdtemp(prefix="dshq_b2_")) / "consensus_snap.db"
    orig_db, orig_ak, argv = M.DB, M.ak_stock_profit_forecast, sys.argv
    called = {"ak": 0}
    M.DB = tmp
    M.ak_stock_profit_forecast = lambda: called.__setitem__("ak", called["ak"] + 1) or pd.DataFrame()
    try:
        sys.argv = ["fetch_consensus_snap.py", "--date", "20261004"]
        rc = M.main()
        check(M._REJECTED["flag"] is True, "B2 非交易日置 _REJECTED（→ 退出码 2）")
        check(rc == 0, "B2 拒绝分支 main() 返回 0（退出码由入口置 2）")
        check(not tmp.exists(), "B2 拒绝时**没有创建库文件/表**（零副作用）")
        check(called["ak"] == 0, "B2 拒绝时没有发起上游取数")
    finally:
        M.DB, M.ak_stock_profit_forecast, sys.argv = orig_db, orig_ak, argv
        M._REJECTED["flag"] = False


# --------------------------------------------------------------------------
# B3：--fill-gaps 无缺口 → 不崩、exit 0
# --------------------------------------------------------------------------
def test_b3_block_trade_idempotent():
    section("B3 fetch_block_trade — --fill-gaps 无缺口不再 IndexError")
    import datetime as _dt
    import data.fetch_block_trade as M
    import data.cnequity_source as CS

    tmpdb = Path(tempfile.mkdtemp(prefix="dshq_b3_")) / "block_trade.db"
    orig_base, orig_td, orig_ex = M.BASE, M._trading_days, CS.exchange_block_trades
    argv = sys.argv
    try:
        M.BASE = tmpdb.parent                       # `_conn()` 写 BASE/"data/cache/block_trade.db"
        # 先在临时库里灌 3 天数据（= "库内已有"），制造**无缺口**场景。
        con = M._conn()
        con.executemany(
            f'INSERT OR REPLACE INTO {M.TABLE} ({",".join(M.COLS)}) VALUES ({",".join("?" * len(M.COLS))})',
            [("600519.SH", "600519", d, 1.0, 1.0, 1.0, None, None, "test", "2026-10-04") for d in
             ("2026-10-02", "2026-10-03", "2026-10-04")])
        con.commit()
        before = con.execute(f"SELECT COUNT(*) FROM {M.TABLE}").fetchone()[0]
        con.close()

        # 真·无缺口：区间 3 天库里都已存在 ⇒ `--fill-gaps` 必须早返回 0，
        # 且**一次上游请求都不发**（旧代码会走到 `days[0]` → IndexError）
        M._trading_days = lambda a, b: [_dt.date(2026, 10, d) for d in (2, 3, 4)]
        calls = {"n": 0}

        def _boom(*a, **k):
            calls["n"] += 1
            raise AssertionError("无缺口时不应请求上游")
        CS.exchange_block_trades = _boom

        sys.argv = ["fetch_block_trade.py", "--start", "2026-10-02", "--end", "2026-10-04",
                    "--fill-gaps", "--dry-run"]
        rc = M.main()
        check(rc == 0, "B3 无缺口 → main() 返回 0（不再 IndexError）", f"rc={rc}")
        check(calls["n"] == 0, "B3 无缺口 → **未发起任何上游请求**（提前返回）", f"calls={calls['n']}")
        con = sqlite3.connect(str(tmpdb.parent / M.DB_DEFAULT))
        after = con.execute(f"SELECT COUNT(*) FROM {M.TABLE}").fetchone()[0]
        con.close()
        check(after == before, "B3 无缺口 → 库内行数不变（无写入）", f"before={before} after={after}")
    except IndexError as e:
        check(False, "B3 无缺口 → 不再 IndexError（days[0] 崩溃）", str(e))
    finally:
        M.BASE, M._trading_days, CS.exchange_block_trades, sys.argv = orig_base, orig_td, orig_ex, argv


# --------------------------------------------------------------------------
# B4：PK 空值闸按列名（cols 顺序 ≠ pk 顺序）
# --------------------------------------------------------------------------
def test_b4_cls_market_pk_gate():
    section("B4 fetch_cls_market — PK 空值闸按列名，不按位置")
    import data.fetch_cls_market as M

    # 每行一个 dict；键=列名。as_of 由路径里的 date 列提供。
    def rec(**kw):
        return kw

    # sector_rotation_cls：pk=[as_of,trade_date,plate_code]，cols 里 rank 插在 plate_code 之前
    spec = M.TABLES["sector_rotation_cls"]
    tmp = Path(tempfile.mkdtemp(prefix="dshq_b4_"))
    import pyarrow  # noqa: F401  (确保有写 parquet 的能力)
    cases = [
        # (说明, 行, 期望保留?)
        ("rank 为空但 PK 齐全 → 合法行必须保留",
         rec(as_of="2026-09-30", trade_date="2026-09-30", rank=None,
             plate_code="BK0001", plate_name="X", change_pct=1.0), True),
        ("plate_code 为空（真 PK 列）→ 必须拦下（否则撞 NOT NULL）",
         rec(as_of="2026-09-30", trade_date="2026-09-30", rank=1,
             plate_code=None, plate_name="X", change_pct=1.0), False),
    ]
    for label, r, keep in cases:
        f = tmp / "r.parquet"
        pd.DataFrame([r]).to_parquet(f, index=False)
        rows, skipped = M._rows_for(spec, f, "", "")
        check((len(rows) == 1) == keep, "B4 sector_rotation_cls: " + label,
              f"rows={len(rows)} skipped={skipped}")

    # wind_stocks_cls：pk=[as_of,plate_code,secu_code]，cols 里 plate_name 插在 secu_code 之前
    spec2 = M.TABLES["wind_stocks_cls"]
    cases2 = [
        ("plate_name 为空但 PK 齐全 → 合法行必须保留",
         rec(as_of="2026-09-30", plate_code="BK0001", plate_name=None,
             secu_code="600519", secu_name="贵州茅台", last_px=1.0, change=1.0, limit_up_days=0), True),
        ("secu_code 为空（真 PK 列）→ 必须拦下",
         rec(as_of="2026-09-30", plate_code="BK0001", plate_name="X",
             secu_code=None, secu_name="贵州茅台", last_px=1.0, change=1.0, limit_up_days=0), False),
    ]
    for label, r, keep in cases2:
        f = tmp / "w.parquet"
        pd.DataFrame([r]).to_parquet(f, index=False)
        rows, skipped = M._rows_for(spec2, f, "", "")
        check((len(rows) == 1) == keep, "B4 wind_stocks_cls: " + label,
              f"rows={len(rows)} skipped={skipped}")

    # 按名取值的实现断言：真 PK 列在 cols 中的位置**不是**前 N 个（证明位置切片本来就是错的）
    for t, specx in (("sector_rotation_cls", spec), ("wind_stocks_cls", spec2)):
        pos = {c: i for i, c in enumerate(specx["cols"])}
        ok = any(pos[c] > i for i, c in enumerate(specx["pk"]))
        check(ok, f"B4 {t}: 确认 pk 列位置 ≠ 前 N 个（位置切片是错的实现）",
              f"pk位置={[pos[c] for c in specx['pk']]}")


# --------------------------------------------------------------------------
# B5：tick 上游未给字段写 NULL + dry-run 零 DDL
# --------------------------------------------------------------------------
def test_b5_tick_astock():
    section("B5 fetch_tick_astock — 上游未给字段 NULL（不写 0）；--dry-run 零副作用")
    import data.fetch_tick_astock as M

    df = pd.DataFrame([{"price": 10.0, "change": 0.1, "volume": 3, "amount": 3000.0, "time": "09:30:00"},
                       {"price": 10.1, "change": 0.2, "volume": 2, "amount": 2000.0, "time": "09:30:03"}])
    rows = M.build_rows("600519.SH", df, "2026-09-30")
    idx = {c: i for i, c in enumerate(M.COLS)}
    for col in ("pvolume", "stock_status", "open_int", "last_settlement", "settlement", "transaction_num"):
        check(all(r[idx[col]] is None for r in rows), f"B5 {col} 全为 NULL（上游未给）",
              f"取值={[r[idx[col]] for r in rows]}")
    check(all(r[idx["volume_delta"]] is not None for r in rows), "B5 volume_delta 仍是真实值（未被误改）")

    # --dry-run 不得建库/建表：把 CACHE_DIR 指到临时目录，dry-run 后该库不该存在
    tmp = Path(tempfile.mkdtemp(prefix="dshq_b5_"))
    orig_cache = M.CACHE_DIR
    M.CACHE_DIR = tmp
    try:
        M.fetch_one = lambda sk, code: df.assign(date="2026-09-30")
        sys.argv = ["fetch_tick_astock.py", "--codes", "600519.SH", "--dry-run"]
        M.main()
        check(not (tmp / "tick.db").exists(), "B5 --dry-run 未创建 tick.db（零 DDL）")
    finally:
        M.CACHE_DIR = orig_cache
        sys.argv = ["fetch_tick_astock.py"]


# --------------------------------------------------------------------------
# B6：is_st 三态（1 / 0 / NULL-未知），"缺失不得静默放行 ST 过滤"
# --------------------------------------------------------------------------
def test_b6_is_st():
    section("B6 is_st 三态 — 缺失留 NULL，未知 ≠ 非 ST")
    from data.cache import DailyCache, is_st_value

    # 1) 值归一表
    for v, exp in ((1, 1), (0, 0), (True, 1), (False, 0), ("1", 1), ("0", 0),
                   ("true", 1), ("False", 0), ("Y", 1), ("n", 0), (None, None),
                   ("", None), (float("nan"), None)):
        got = is_st_value(v)
        check(got == exp or (got is None and exp is None), f"B6 is_st_value({v!r}) → {exp}", f"got={got!r}")
    for bad in ("maybe", "2", 7, "是"):
        try:
            is_st_value(bad)
            check(False, f"B6 is_st_value({bad!r}) 应抛 ValueError（拒绝静默判非 ST）")
        except ValueError:
            check(True, f"B6 is_st_value({bad!r}) 抛 ValueError（拒绝静默判非 ST）")

    # 2) 写库：缺失 → NULL（不是 0）
    tmpdb = Path(tempfile.mkdtemp(prefix="dshq_b6_")) / "bars.db"
    cache = DailyCache(db_path=tmpdb)
    df = pd.DataFrame([
        {"date": "2026-09-29", "open": 1, "high": 1, "low": 1, "close": 1,
         "preclose": 1, "volume": 1, "amount": 1, "turn": 1, "pct_chg": 1},          # 完全没有 is_st 列
        {"date": "2026-09-30", "open": 1, "high": 1, "low": 1, "close": 1,
         "preclose": 1, "volume": 1, "amount": 1, "turn": 1, "pct_chg": 1, "is_st": None},  # is_st 为空
    ])
    cache.put_daily("600519.SH", df)
    con = sqlite3.connect(str(tmpdb))
    got = con.execute("SELECT date, is_st, is_st IS NULL FROM daily_bar ORDER BY date").fetchall()
    con.close()
    check(all(r[2] == 1 for r in got), "B6 缺列/空值 → is_st 落库为 SQL NULL（不是 0）", f"实测={got}")

    # 3) ★核心断言：ST 过滤在缺失时**不会静默放行**
    #    生产口径：`... AND is_st=0`（保留非 ST）/ `WHERE is_st=1`（取 ST 名单）/ `!= 0`（非 ST 计数）
    con = sqlite3.connect(str(tmpdb))
    n_non_st = con.execute("SELECT COUNT(*) FROM daily_bar WHERE is_st=0").fetchone()[0]
    n_st = con.execute("SELECT COUNT(*) FROM daily_bar WHERE is_st=1").fetchone()[0]
    n_unknown = con.execute("SELECT COUNT(*) FROM daily_bar WHERE is_st IS NULL").fetchone()[0]
    n_total = con.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
    con.close()
    check((n_non_st, n_st, n_unknown, n_total) == (0, 0, 2, 2),
          "B6 ★缺失时 is_st=0 / is_st=1 都不命中 → ST 过滤**不会**把未知当非 ST 放行",
          f"非ST={n_non_st} ST={n_st} 未知={n_unknown} 总={n_total}")
    check(n_non_st == 0, "B6 `... AND is_st=0` 不会保留未知行（旧实现这里会是 2 = 静默放行）",
          f"n_non_st={n_non_st}")

    # 4) fetcher_baostock：'1'/'0' 正常识别；形态无法识别时**抛错**而不是全 0
    import data.fetcher_baostock as FB
    import data.cache as _C
    src = Path(FB.__file__).read_text(encoding="utf-8")
    csrc = Path(_C.__file__).read_text(encoding="utf-8")
    code_lines = [ln for ln in csrc.splitlines() if not ln.lstrip().startswith("#")]
    check(not any('int(r.get("is_st") or 0)' in ln for ln in code_lines),
          "B6 data/cache.py 代码里（非注释）不再有 `int(r.get('is_st') or 0)`")
    check(csrc.count('is_st_value(r.get("is_st"))') == 2,
          "B6 data/cache.py 两处写入路径都改走 is_st_value()",
          f"命中={csrc.count('is_st_value(r.get(chr(34)))')}")
    check('.map({"1": 1, "0": 0})' not in src, "B6 fetcher_baostock 里没有旧 map+零填充（B6 前身）")
    check("is_st_value" in src and "拒绝静默全判非 ST" in src,
          "B6 fetcher_baostock 用 is_st_value + 全不可识别即抛错")


# --------------------------------------------------------------------------
def main() -> int:
    print("=" * 78)
    print("DSHQuant B 组下载器修复回归测试（全部库建在临时目录，不碰生产库）")
    print("=" * 78)
    for fn in (test_b1_index_valuation, test_b2_consensus_snap, test_b3_block_trade_idempotent,
               test_b4_cls_market_pk_gate, test_b5_tick_astock, test_b6_is_st):
        try:
            fn()
        except Exception:                                                       # noqa: BLE001
            FAILS.append(f"{fn.__name__} 抛异常")
            print(f"  FAIL {fn.__name__} 抛异常：\n{traceback.format_exc()}")
    print("\n" + "=" * 78)
    print(f"合计：PASS={len(PASSES)}  FAIL={len(FAILS)}")
    if FAILS:
        print("失败明细：")
        for f in FAILS:
            print("  - " + f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())

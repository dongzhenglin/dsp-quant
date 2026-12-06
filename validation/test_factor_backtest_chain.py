# -*- coding: utf-8 -*-
r"""validation/test_factor_backtest_chain.py — ★R363 组：因子全量回测（factor_backtest）链路

为什么有这一组（2026-11-18 业主报障）
-------------------------------------
业主原话：「"因子全量回测（factor_backtest · top20% → T+1 · 前 30）
暂无回测数据（factor_backtest 当前为空表）" 请修复优化」。

现场（2026-11-18 13:4x 实测）：
  · `data/cache/unified.db` 里 **没有 `factor_backtest` 表**（不是空表，是缺失）；
  · 产出者 `data/build_factor_backtest_db.py` 直接打印「无 daily_scores 数据」；
  · 真因 = 发布器的 `daily_*.csv` **表头只有 code + *_rank，没有 date 列**（数据日在文件名
    `daily_<数据日8位>_<生成时间戳>.csv` 里），而旧实现硬性要求 `date` 列 ⇒ 72 个文件全被跳过；
  · 页面还把「表缺失」写成「当前为空表」，读者无法区分「没建表」与「表里没数据」。

修法：① `_read_daily()` 的数据日「行内 date 优先、文件名兜底」（统一 YYYY-MM-DD）；
     ② 页面按后端 `missing`/`hint` 分三态（缺失 / 0 行 / 有行无样本）；
     ③ `db_view` 的修复 hint 从错误的「20:05 日链 8.685 步已内置」改为
        「dev_auto 每 4h 的 8.685 子步」（日链里没有这一步）。

断言：
  A1 文件名数据日解析：`daily_20261117_...` → 2026-11-17；无日期文件名 ⇒ ""
  A2 `_norm_date` 三写法（2026-11-17 / 2026/11/17 / 20261117）+ 坏值不猜
  A3 ★活体（无 date 列，即真实产物形态）：`_read_daily()` 仍能读出 date/code/*_rank
  A4 活体（有 date 列，旧形态）：date 归一化为 YYYY-MM-DD
  B1 线上 unified.db：factor_backtest 存在、有行、8 列齐备、date_range 形如起~止
  C1 接线：页面用 missing/hint；db_view 的 hint 点名 dev_auto 且不再写「日链已内置」
  D1 线上 `live_db_view()`：表 missing=False 且 n>0

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_factor_backtest_chain.py
"""
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
if str(BASE / "deck") not in sys.path:
    sys.path.insert(0, str(BASE / "deck"))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R363 组：factor_backtest 链路 ==")
import data.build_factor_backtest_db as bfb                     # noqa: E402

print("-- A 数据日解析 --")
check("A1 文件名数据日：daily_20261117_20261117_215106.csv → 2026-11-17；无日期 ⇒ 空",
      bfb._date_from_name("daily_20261117_20261117_215106.csv") == "2026-11-17"
      and bfb._date_from_name("foo.csv") == "",
      "%r / %r" % (bfb._date_from_name("daily_20261117_20261117_215106.csv"),
                   bfb._date_from_name("foo.csv")))
check("A2 `_norm_date`：2026-11-17 / 2026/11/17 / 20261117 都归一；坏值不猜",
      bfb._norm_date("2026-11-17") == "2026-11-17"
      and bfb._norm_date("2026/11/17") == "2026-11-17"
      and bfb._norm_date("20261117") == "2026-11-17"
      and bfb._norm_date("") == "" and bfb._norm_date(None) == "" and bfb._norm_date("x") == "")

print("-- A3/A4 活体 _read_daily（临时目录，替换 DAILY_DIR） --")
_tmp = Path(tempfile.mkdtemp(prefix="facbt_guard_"))
_old_dir = bfb.DAILY_DIR
try:
    # A3：真实产物形态 —— 没有 date 列，数据日只在文件名里
    (_tmp / "daily_20260105_20260105_120000.csv").write_text(
        "code,foo_rank,bar_rank\n000001.SZ,0.9,0.1\n600519.SH,0.8,\n", encoding="utf-8")
    bfb.DAILY_DIR = _tmp
    _df = bfb._read_daily()
    check("A3 ★活体（无 date 列）：仍能读出 date=2026-01-05 与 *_rank 列（旧实现 0 行）",
          len(_df) == 2 and list(_df.columns)[:2] == ["date", "code"]
          and set(_df["date"]) == {"2026-01-05"} and "foo_rank" in _df.columns,
          "rows=%d cols=%s" % (len(_df), list(_df.columns)[:4]))

    # A4：旧形态 —— 有 date 列（各种写法都要归一）
    _tmp2 = Path(tempfile.mkdtemp(prefix="facbt_guard2_"))
    try:
        (_tmp2 / "daily_20260106_20260107_090000.csv").write_text(
            "date,code,foo_rank\n2026/1/6,000001.SZ,0.7\n", encoding="utf-8")
        bfb.DAILY_DIR = _tmp2
        _df2 = bfb._read_daily()
        check("A4 旧形态（有 date 列）：归一成 YYYY-MM-DD 后保留",
              len(_df2) == 1 and str(_df2["date"].iloc[0]) == "2026-01-06"
              and "foo_rank" in _df2.columns, str(_df2.to_dict("records")))
    finally:
        import shutil
        shutil.rmtree(_tmp2, ignore_errors=True)
finally:
    bfb.DAILY_DIR = _old_dir
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

print("-- B 线上表 --")
_db = BASE / "data" / "cache" / "unified.db"
_ok_b, _row = False, None
try:
    _con = sqlite3.connect("file:%s?mode=ro" % str(_db).replace("\\", "/"), uri=True)
    _cols = [r[1] for r in _con.execute("pragma table_info(factor_backtest)").fetchall()]
    _n = _con.execute("select count(*) from factor_backtest").fetchone()[0]
    _row = _con.execute("select factor, avg_ret, win_rate, n_samples, ic, date_range "
                        "from factor_backtest limit 1").fetchone()
    _con.close()
    _need = {"factor", "horizon", "avg_ret", "win_rate", "n_samples", "ic",
             "date_range", "updated"}
    import re as _re
    _ok_b = bool(_n) and _need <= set(_cols) and bool(
        _re.match(r"^\d{4}-\d{2}-\d{2}~\d{4}-\d{2}-\d{2}$", str(_row[5] if _row else "")))
    _det = "n=%s cols=%s row=%s" % (_n, _cols, _row)
except Exception as e:                                          # noqa: BLE001
    _det = "%s: %s" % (type(e).__name__, e)
check("B1 线上 unified.db：factor_backtest 存在、有行、8 列齐备、date_range 形如起~止",
      _ok_b, _det)

print("-- C 接线 --")
_page = (BASE / "ui_v2" / "pages" / "data.html").read_text(encoding="utf-8", errors="replace")
_la = (BASE / "deck" / "live_api.py").read_text(encoding="utf-8", errors="replace")
check("C1 页面空态用 missing/hint（缺表 ≠ 空表）；db_view 的 hint 点名 dev_auto、不再写「日链已内置」",
      "bt.missing" in _page and "bt.hint" in _page
      and "dev_auto" in _la and "日链 8.685 步已内置" not in _la,
      "page_missing=%s page_hint=%s hint_ok=%s"
      % ("bt.missing" in _page, "bt.hint" in _page,
         ("dev_auto" in _la and "日链 8.685 步已内置" not in _la)))

print("-- D 线上接口 --")
try:
    import live_api
    _d = live_api.live_db_view()
    _t = ((_d.get("tables") or {}).get("factor_backtest") or {})
    check("D1 live_db_view：factor_backtest missing=False 且 n>0",
          _d.get("ok") is True and _t.get("missing") is False and int(_t.get("n") or 0) > 0,
          "missing=%s n=%s updated=%s" % (_t.get("missing"), _t.get("n"), _t.get("updated")))
except Exception as e:                                          # noqa: BLE001
    check("D1 live_db_view：factor_backtest missing=False 且 n>0", False,
          "%s: %s" % (type(e).__name__, e))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)

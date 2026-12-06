# -*- coding: utf-8 -*-
r"""validation/test_trade_calendar_sync.py — ★R356 组：本地已收盘日历必须自己走到今天

为什么有这一组（R356 现场）
--------------------------
`sector.db::trading_calendar` 是「最近已收盘交易日」的唯一事实源 ——
`data/trade_calendar.py::latest_closed_trade_date()` 只查它（不查官方排定表，
原因见该函数 docstring：写未来日会污染 `MAX(date)`）。

2026-10-17 实测：该表 **MAX(date)=20261008**，而官方排定表里 10-09/10-12/10-13/10-14/
10-15/10-16 都是交易日。后果不是"日历不准"这么轻：

  · `data/fetch_consensus_snap.py::main()` 的 as_of = `latest_closed_trade_date()`
    ⇒ 恒为 20261008 ⇒「[consensus] 20261008 快照已存在（2441 行）→ 跳过（--force 覆盖）」
    ⇒ **补下载点多少轮，`consensus_snap` 水位一格不动**（业主 m03569 报障）；
  · 一切以「最近已收盘交易日」派生 as_of 的快照域同样停摆。

根因不是"没有维护器"，而是**维护器从来没被调用**：`data/backfill_trading_calendar.py`
（`--source bars`：从 `bars.db` 的 `SH.000001` 真实成交日派生、并把区间内缺失的日历日补 0）
早就存在，但 `config/tasks.yaml` 与 `data/daily_pipeline.py` 里**都没有它**
（grep `calendar` 零命中）⇒ 表止步于一次性迁移的快照（`data/migration/m06_base.py`）。

R356 修法（**不新增第二个实现**）：把既有维护器挂进日线管道，且**紧跟日线增量之后**
（它只能从真实成交日派生 —— 当天日线没入库就推不动），`soft=True`（日历失败不阻断行情入库）。

断言：
  A1 `_run_bars` 从 `bars.db::daily_bar` 的 `SH.000001` 派生交易日（不是拍脑袋的排定表）
  A2 区间内缺失的日历日补 0（"某天是不是交易日"可直查）
  A3 来源一只覆盖 `bars` 的 [首日, 末日]（**结构上不可能写未来日**）
  A4 日线管道挂了它，且**排在日线增量之后**（顺序是硬不变量）
  A5 反证：`latest_closed_trade_date()` 确实被表日期上界约束（冻结表 ⇒ 冻结答案）
  A6 来源一为默认（管道裸调即 bars 口径），`--into` 被忽略（不会误写 official 表）
  B1 本地日历**无未来日**
  B2 最近 30 天**无缺日**（含休市日 0 行）
  B3 `latest_closed_trade_date()` == 官方排定表里 <= 今天的最后一个交易日
  B4 本组已登记进 `validation/README.md`

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_trade_calendar_sync.py
"""
import io
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def closed_oracle_verdict(local, off_today, off_prev, bars_has_today):
    """纯函数：`latest_closed_trade_date()` 是否落在「已收盘且已入库」的正确位置。

    ★R669（跨日边界）：原判据只说「== 官方排定表里 <= 今天的最后一个交易日」，
    而**今天在收盘入库之前**（实测 2026-11-27 00:1x，今天的日线还没入库）本地表只能到**昨天**
    —— 于是每跨过午夜就假红一次（实测：本地 2026-11-26 / 官方 2026-11-27）。
    正确判据（两种合法情形 + 一种非法）：
      ① `local == off_today`：**合法，但要求今天的日线已入库**（否则就是本地日历没推进）；
      ② `local == off_prev` ：**合法**（今天还没收盘/没入库，本地停在昨天是正确的）；
      ③ 其它 ⇒ 非法。
    """
    if local == off_today:
        return (bool(bars_has_today), "local==官方今天（要求今天日线已入库）")
    if local == off_prev:
        return (True, "local==官方今天之前的最后一个交易日（今天尚未入库，正常）")
    return (False, "local 既不是官方今天、也不是官方前一个交易日")


from data import trade_calendar as tc  # noqa: E402

BF = BASE / "data" / "backfill_trading_calendar.py"
SRC = io.open(BF, encoding="utf-8-sig").read()
PIPE = io.open(BASE / "data" / "daily_pipeline.py", encoding="utf-8-sig").read()

print("== R356 组：本地已收盘日历自动走到今天 ==")
print("-- A 机制 / 接线 / 反证 --")

check("A1 维护器存在，且从 bars.db 的 SH.000001 真实成交日派生",
      BF.is_file()
      and "FROM daily_bar WHERE code='SH.000001'" in SRC
      and 'replace("-", "")[:8]' in SRC)
check("A2 区间内缺失的日历日补 0（非交易日可直查）",
      "miss.append((s, 0))" in SRC
      and 'INSERT OR REPLACE INTO %s (date, is_trading_day) VALUES (?,?)' in SRC)
check("A3 来源一只覆盖 bars 的 [首日, 末日]（结构上不写未来日）",
      "d1 = date(int(days[-1][:4])" in SRC and "while cur <= d1:" in SRC)
# ★R669：跨日边界的**判据反证**（纯函数，四情形）—— 这条是本轮假红的根因
check("A7 ★反证：跨日边界四情形（今天且已入库 / 今天但未入库 / 昨天 / 都不是）",
      closed_oracle_verdict("2026-11-27", "2026-11-27", "2026-11-26", True)[0] is True
      and closed_oracle_verdict("2026-11-27", "2026-11-27", "2026-11-26", False)[0] is False
      and closed_oracle_verdict("2026-11-26", "2026-11-27", "2026-11-26", False)[0] is True
      and closed_oracle_verdict("2026-11-20", "2026-11-27", "2026-11-26", True)[0] is False)

_i_bars = PIPE.find("incremental_daily_astock.py")
_i_cal = PIPE.find("backfill_trading_calendar.py")
check("A4 日线管道挂了维护器，且排在日线增量之后（当日 bar 入库后才推得动）",
      _i_cal >= 0 and _i_bars >= 0 and _i_bars < _i_cal,
      "bars=%d cal=%d" % (_i_bars, _i_cal))
check("A4b 它是 soft 步骤（日历失败不阻断行情入库）",
      "backfill_trading_calendar.py" in PIPE
      and "交易日历维护（bars 派生 → 今天）" in PIPE
      and "timeout=300, soft=True" in PIPE[PIPE.find("交易日历维护（bars 派生 → 今天）"):][:400])

# 反证：latest_closed_trade_date() 真的受表内日期上界约束 —— 表不推进，答案就不推进
_frozen = tc.latest_closed_trade_date(as_of="2026-10-08")
_moved = tc.latest_closed_trade_date(as_of="2026-10-16")
check("A5 反证：表若停在 2026-10-08，as_of 就只有 2026-10-08；表推进后即前进",
      _frozen == "2026-10-08" and _moved == "2026-10-16",
      "frozen=%s moved=%s" % (_frozen, _moved))
check("A6 来源一为默认（管道裸调即 bars 口径），--into 对来源一无效",
      'default="bars"' in SRC and "来源一（bars 派生）固定写 trading_calendar" in SRC)

print("-- B 库真状态 / 登记 --")
_today8 = tc._d8(tc.today_cst())
_end8 = (datetime.strptime(_today8, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")  # ★R373：缺日窗口**截至昨日** —— 今日行由当日管道（19:05 起）写入；# 原来含今天 ⇒ 每个交易日在管道跑之前、以及每个非交易日（周六/周日）都会假红。# （实测 2026-11-21 周六：缺 1 天 = 20261121，其余 29 天齐全）
db = tc.cache_db()
con = sqlite3.connect(str(db), timeout=10)
try:
    _fut = [r[0] for r in con.execute(
        "SELECT date FROM %s WHERE date>? ORDER BY date" % tc.LOCAL_TABLE, (_today8,))]
    _mx = con.execute("SELECT MAX(date) FROM %s" % tc.LOCAL_TABLE).fetchone()[0]
    check("B1 本地日历无未来日（MAX <= 今天）", not _fut and (_mx or "") <= _today8,
          "MAX=%s 未来日=%s" % (_mx, _fut[:5]))

    _have = {r[0] for r in con.execute(
        "SELECT date FROM %s WHERE date>=?" % tc.LOCAL_TABLE,
        ((datetime.strptime(_today8, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d"),))}
    _need, _d = [], datetime.strptime(_today8, "%Y%m%d") - timedelta(days=29)
    while _d.strftime("%Y%m%d") <= _end8:
        _need.append(_d.strftime("%Y%m%d"))
        _d += timedelta(days=1)
    # ★2026-11-22 R399：窗口「截至昨日」在**周日/节后**仍会假红 —— 表的上界只能是最后一个
    #   **真实成交日**（A3/B1：结构上不写未来日），故上界之后的休市日（如周六）本来就没有行。
    #   判据改为：① 窗口内**官方交易日**必须都有行；② 休市日只要求在**表上界以内**有 0 行。
    _official_tr = {r[0] for r in con.execute(
        "SELECT date FROM %s WHERE is_trading_day=1" % tc.OFFICIAL_TABLE)}
    _miss_tr = [x for x in _need if x in _official_tr and x not in _have]
    _inside = {x for x in _need if _mx and x <= _mx}
    _miss_off = [x for x in _inside if x not in _have and x not in _official_tr]
    _miss = sorted(set(_miss_tr) | set(_miss_off))
    check("B2 最近 30 天无缺日（交易日必齐；休市日仅在表上界内要求 0 行）", not _miss,
          "缺 %d 天：%s（交易日 %d / 休市日 %d）"
          % (len(_miss), _miss[:6], len(_miss_tr), len(_miss_off)))
finally:
    con.close()

_local_last = tc.latest_closed_trade_date()


def _official_prev(d8: str):
    """官方排定表里 **<= d8** 的最后一个交易日（ISO）；20 天内找不到 ⇒ None。"""
    d = datetime.strptime(d8, "%Y%m%d")
    for _ in range(20):
        flag, basis = tc.official_lookup(d.strftime("%Y%m%d"))
        if flag and basis == tc.BASIS_OFFICIAL:
            return d.strftime("%Y-%m-%d")
        d -= timedelta(days=1)
    return None


_off_today = _official_prev(_today8)
_prev8 = (datetime.strptime(_today8, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
_off_prev = _official_prev(_prev8)
_bars_has_today = False
try:
    _bdb = BASE / "data" / "cache" / "bars.db"
    if _bdb.exists() and _local_last:
        _bc = sqlite3.connect("file:%s?mode=ro" % _bdb.as_posix(), uri=True, timeout=15)
        try:
            _bars_has_today = bool(_bc.execute(
                # ★2026-11-27：指数**没有复权概念**，`data/fetch_index_daily.py` 只写 adjust='none'
                #   （qfq 的指数行停在 2026-09-28，按 qfq 查会恒假红）；这里接受 none/qfq 任一口径。
                "SELECT 1 FROM daily_bar WHERE code='SH.000001' AND adjust IN ('none','qfq') "
                "AND date=? LIMIT 1",
                (_local_last,)).fetchone())
        finally:
            _bc.close()
except Exception:                                                   # noqa: BLE001
    _bars_has_today = False
_ok, _why = closed_oracle_verdict(_local_last, _off_today, _off_prev, _bars_has_today)
check("B3 latest_closed_trade_date() 落在「已收盘且已入库」的正确位置（跨日边界同尺）",
      _off_today is None or _ok,
      "本地=%s ｜ 官方今日=%s ｜ 官方前一交易日=%s ｜ 今日日线在库=%s ｜ %s"
      % (_local_last, _off_today, _off_prev, _bars_has_today, _why))

_readme = io.open(BASE / "validation" / "README.md", encoding="utf-8").read()
check("B4 本组已登记进 validation/README.md", "test_trade_calendar_sync.py" in _readme)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)

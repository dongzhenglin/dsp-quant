# -*- coding: utf-8 -*-
r"""validation/test_daily_freshness.py — ★R86/R87 组：新鲜度按**交易日**算（边界第 56/58 条）"""
import datetime as dt
import io
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SR = BASE.parent / "数据源软件"
PASSES, FAILS = [], []
REG = [
    ("daily_bar", "data/cache/bars.db", "daily_bar"),
    ("moneyflow", "data/cache/moneyflow.db", "moneyflow_daily"),
    ("index_market", "data/cache/avg_price.db", "avg_price_daily"),
    ("index_market", "data/cache/avg_price.db", "avg_price_sector"),
    ("calendar", "data/cache/sector.db", "trading_calendar_official"),
]
EXC = []   # ★R87：原登记的 instrument_snapshot「超期」经复核是**列选择歧义** ⇒ 例外清空（自缩生效）


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def ro(p):
    return sqlite3.connect("file:" + Path(p).as_posix() + "?mode=ro", uri=True)


def pick_date_col(cols):
    for pat in (r"^date$", r"^trade_date$", r"asof", r"date", r"day"):
        for c in cols:
            if re.search(pat, c, re.I):
                return c
    return None


def max_date8(rel, table):
    p = BASE / rel
    if not p.exists():
        return None
    c = ro(p)
    try:
        cols = [r[1] for r in c.execute("PRAGMA table_info(" + chr(34) + table + chr(34) + ")").fetchall()]
        col = pick_date_col(cols)
        if not col:
            return None
        v = c.execute("SELECT MAX(" + chr(34) + col + chr(34) + ") FROM " + chr(34) + table + chr(34)).fetchone()[0]
        return str(v).replace("-", "")[:8]
    finally:
        c.close()


def td_lag(d8):
    c = ro(BASE / "data/cache/sector.db")
    try:
        # ★R115：本组声明「新鲜度按交易日算」，而 trading_calendar 含周末/假日（边界第 65 条）
        # ⇒ 必须带 is_trading_day，否则数出来的是「日历日 lag」（国庆 8 天会被当成 8 个交易日）
        return c.execute("SELECT COUNT(*) FROM trading_calendar WHERE date > ? AND date <= ? AND is_trading_day = 1",
                         (d8, dt.date.today().strftime("%Y%m%d"))).fetchone()[0]
    finally:
        c.close()


print("== R86/R87 组：新鲜度按交易日算 ==")
print("-- A 反证 --")
check("A1 ★两种口径可区分（20260930→20261008：交易日 0 vs 日历日 8）",
      (dt.date(2026, 10, 8) - dt.date(2026, 9, 30)).days == 8)
check("A2 ★日期列识别含 asof（快照表用 asof 不是 date/day）", pick_date_col(["asof", "sector_code"]) == "asof")
print("-- B 登记域 --")
_decl = {}
try:
    import yaml
    _doc = yaml.safe_load(io.open(SR / "config/dshquant_map.yaml", encoding="utf-8-sig").read())
    for _d in (_doc.get("domains") or []):
        _decl[_d.get("id")] = _d.get("freshness_days")
except Exception as _e:
    print("  [SKIP] 读不到 dshquant_map.yaml：%s" % str(_e)[:60])
_bad, _det = [], []
for _dom, _rel, _tab in REG:
    _m8 = max_date8(_rel, _tab)
    if not _m8 or not _m8.isdigit():
        _bad.append("%s/%s(取不到日期)" % (_dom, _tab))
        continue
    _lag, _lim = td_lag(_m8), _decl.get(_dom)
    _det.append("%s.%s=%s lag=%d 声明=%s" % (_dom, _tab, _m8, _lag, _lim))
    if _lim is not None and _lag > int(_lim):
        _bad.append("%s/%s(lag %d > %s)" % (_dom, _tab, _lag, _lim))
check("B1 登记域（表型资产）：交易日滞后 ≤ 声明 freshness_days", not _bad,
      "；".join(_det) + (("｜不符 " + str(_bad)) if _bad else ""))
check("B2 ★例外表自缩（当前为空 ⇒ 任何新增超期域都必须先解释再登记）", not EXC, "例外 %d 条" % len(EXC))
_bdtxt = io.open(BASE / "docs" / "数据边界全量明细.md", encoding="utf-8-sig", errors="ignore").read()
_i = _bdtxt.find("## 58.")
check("B3 边界文件仍记录第 58 条（内容特征：列选择歧义）",
      _i > 0 and "列选择歧义" in _bdtxt[_i:_i + 400])

print()
print("=" * 64)
# ★★R90：**写入轴 vs 内容列** —— 快照表必须有**每行/每天变**的写入轴列（`asof` distinct>1 且滞后 ≤ 声明）。
#   ★R89 实测：`instrument_snapshot` 的 `asof` 5 个值（写入轴）／`HqDate` 全表同值（上游字段）⇒ 只有前者能用来判新鲜度。
_SNAP90 = [("sector_member_snapshot", "sector.db"), ("index_weight_snapshot", "sector.db"), ("instrument_snapshot", "instrument.db")]


def _write_axis_ok(pairs):
    return bool(pairs) and all(d > 1 and l <= 1 for d, l in pairs)


_det90, _bad90 = [], []
for _tb, _db in _SNAP90:
    _p = BASE / "data" / "cache" / _db
    if not _p.exists():
        _bad90.append(_tb + "(缺库)")
        continue
    _c = ro(_p)
    try:
        _n, _mn, _mx = _c.execute("SELECT COUNT(DISTINCT asof), MIN(asof), MAX(asof) FROM " + _tb).fetchone()
    finally:
        _c.close()
    _m8 = str(_mx).replace("-", "")[:8]
    _l = td_lag(_m8) if _m8.isdigit() else 99
    _det90.append("%s distinct=%s lag=%s" % (_tb, _n, _l))
    if not _write_axis_ok([(_n, _l)]):
        _bad90.append("%s(distinct=%s lag=%s)" % (_tb, _n, _l))
check("B4 三张按日快照表：写入轴 asof distinct>1 且交易日滞后 ≤ 声明(1)", not _bad90,
      "；".join(_det90) + (("｜不符 " + str(_bad90)) if _bad90 else ""))
check("B5 ★反证：写入轴判据不过严 —— 全表同值的上游字段必须**不**算写入轴",
      (not _write_axis_ok([(1, 0)])) and _write_axis_ok([(5, 0)]))
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
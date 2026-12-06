# -*- coding: utf-8 -*-
r"""data/adjustment_factors.py — C 方案的**数据契约**：复权因子表（存因子，不存复权价）

═══ 为什么（2026-11-21，借鉴 khQuant `stock_db.py:441 adjustment_factors`）═══
现状：`bars.db::daily_bar` 直接存成品 `adjust='qfq'/'hfq'/'none'` 三套价；
一旦厂商基准变化，只能"事后重锚"（R391 的 A 方案）。真正的 C 方案是存
**不复权原始价 + 每只每事件的复权因子**，任意基准按需计算（含"当日基准"PIT）。

本模块只做**契约与读路径**，不迁移存量：
1. `adjustment_factors(code, effective_date, adjustment_type, factor, factor_version,
   checksum, source, captured_at)` —— 单事件乘数 k（语义与 R391 的 A 方案一致：
   对 `date < effective_date` 的价格乘 k）。
2. `save_factors(..., force=False)` —— 默认 `INSERT OR IGNORE`（**只增不改**，同 khQuant
   `DO NOTHING`），`force=True` 才覆盖；每次写入带 `factor_version` + `checksum`（可复现/防混批）。
3. `derive_qfq(raw_df, factors, asof=None)` —— `P_qfq(t) = P_raw(t) × Π_{t<e≤asof} k_e`。
   `asof` 缺省 = 最后一行（锚定末行）；给 `asof` 即**当日基准前复权**（PIT 稳定）。
4. `coverage_report()` —— **诚实报缺口**：多少只有因子、多少只有不复权历史（C 的硬前置）。

═══ 现状与边界（不假装）═══
* 因子表当前来源 = R391 的 A 方案台账（`qfq_reanchor.db::reanchor_log`，249 个事件），
  即"最近一轮除权"的精确 k；**2018 年前的事件没有台账**，需另建。
* `adjust='none'` 的系统性历史只到 **2026-09-08 起**（`backfill_none_bars.py`），
  1990~2025 的不复权全历史仍是**未完成的数据工程**（`coverage_report` 出实测数字）。
  ⇒ 读路径现在只在"有不复权行"的区间可用；其余仍走 `price_basis` 的收益链重建。

用法：
    python data/adjustment_factors.py --seed-from-ledger   # 用 A 方案台账灌因子
    python data/adjustment_factors.py --coverage           # 报 C 的覆盖缺口
    python data/adjustment_factors.py --selftest
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
try:
    from data.cache import CACHE_DIR as _CACHE
except Exception:                                              # pragma: no cover
    _CACHE = BASE / "data" / "cache"

DB = _CACHE / "adjustment_factors.db"
BARS = _CACHE / "bars.db"
VALUATION = _CACHE / "valuation.db"   # 2016 前不复权 close 的本地来源（baostock 估值表）
LEDGER = _CACHE / "qfq_reanchor.db"
OHLC = ("open", "high", "low", "close")

__all__ = ["DB", "build_from_raw", "derive_qfq", "coverage_report",
           "factor_multiplier", "load_factors", "save_factors", "seed_from_ledger",
           "selftest"]

DDL = """
CREATE TABLE IF NOT EXISTS adjustment_factors (
    code            TEXT NOT NULL,
    effective_date  TEXT NOT NULL,
    adjustment_type TEXT NOT NULL,
    factor          REAL NOT NULL,
    factor_version  TEXT NOT NULL,
    checksum        TEXT NOT NULL,
    source          TEXT NOT NULL,
    captured_at     TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (code, effective_date, adjustment_type)
)
"""


def _con(path=DB, ro=False):
    if ro:
        return sqlite3.connect("file:%s?mode=ro" % Path(path).as_posix(), uri=True, timeout=30)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


def ensure_schema(con):
    con.execute(DDL)
    return con


def checksum_of(rows) -> str:
    """因子批次的稳定校验和（排序后逐行 `code|date|type|%.10f`）。

    接受 3 元组 `(code, date, k)`（type 默认 qfq）或 4 元组 `(code, date, type, k)`。
    """
    def _fmt(r):
        if len(r) == 3:
            return "%s|%s|qfq|%.10f" % (r[0], r[1], float(r[2]))
        return "%s|%s|%s|%.10f" % (r[0], r[1], r[2], float(r[3]))
    lines = sorted(_fmt(r) for r in rows)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def save_factors(rows, version, source, force=False, con=None, type_="qfq") -> dict:
    """写因子批次。rows = [(code, effective_date, factor), ...]

    默认 `INSERT OR IGNORE`（只增不改）；`force=True` 才 `REPLACE`。
    返回 ``{inserted, ignored, version, checksum}``（ignored 由变更前后行数差得出）。
    """
    rows = [(str(c), str(d)[:10], type_, float(k)) for c, d, k in rows]
    if not rows:
        return {"inserted": 0, "ignored": 0, "version": version, "checksum": checksum_of([])}
    own = con is None
    con = con or _con()
    ensure_schema(con)
    before = con.execute("SELECT COUNT(*) FROM adjustment_factors").fetchone()[0]
    cs = checksum_of(rows)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    params = [(c, d, t, k, version, cs, source, now) for c, d, t, k in rows]
    if force:
        con.executemany(
            "INSERT OR REPLACE INTO adjustment_factors (code, effective_date, adjustment_type, "
            "factor, factor_version, checksum, source, captured_at) VALUES (?,?,?,?,?,?,?,?)",
            params)
    else:
        con.executemany(
            "INSERT OR IGNORE INTO adjustment_factors (code, effective_date, adjustment_type, "
            "factor, factor_version, checksum, source, captured_at) VALUES (?,?,?,?,?,?,?,?)",
            params)
    con.commit()
    after = con.execute("SELECT COUNT(*) FROM adjustment_factors").fetchone()[0]
    out = {"inserted": int(after - before), "ignored": int(len(rows) - (after - before)),
           "version": version, "checksum": cs}
    if own:
        con.close()
    return out


def load_factors(codes=None, type_="qfq", con=None) -> dict:
    """→ {code: [(effective_date, factor), ...] 升序}（同一 code 的事件按日期排序）"""
    own = con is None
    con = con or _con(ro=True)
    try:
        sql = ("SELECT code, effective_date, factor FROM adjustment_factors "
               "WHERE adjustment_type=?")
        args = [type_]
        if codes:
            codes = [str(c).upper() for c in codes]
            sql += " AND code IN (%s)" % ",".join("?" * len(codes))
            args += codes
        sql += " ORDER BY code, effective_date"
        out = {}
        for code, d, k in con.execute(sql, args):
            out.setdefault(code, []).append((str(d), float(k)))
        return out
    finally:
        if own:
            con.close()


def factor_multiplier(events, date: str) -> float:
    """某日价格 → 锚定末行 qfq 的累计乘数：Π_{e > date} k_e（events 升序）"""
    m = 1.0
    for d, k in events:
        if d > str(date):
            m *= float(k)
    return m


def derive_qfq(raw_df, factors_by_code, asof=None, code=None):
    """不复权表 → 前复权表（P_qfq(t) = P_raw(t) × Π_{t<e≤asof} k_e）。

    raw_df     : 必须含 `code`、`date`（或索引）与 OHLC 列
    factors_by_code : `load_factors()` 的输出
    asof       : 锚定日（None=最后一行）；给 asof 即"当日基准前复权"
    返回新 DataFrame（不修改入参）；无因子的 code 原样保留。
    """
    import pandas as pd

    if raw_df is None or len(raw_df) == 0:
        return raw_df
    df = raw_df.copy()
    if "date" not in df.columns:
        df = df.reset_index().rename(columns={df.index.name or "index": "date"})
    df["date"] = df["date"].astype(str).str[:10]
    if "code" not in df.columns:
        # 单只帧：显式给 code，或退化为占位（此时按 code=None 查不到因子 → 原样返回）
        df["code"] = str(code).upper() if code else "__single__"
    out = []
    for code, g in df.groupby("code", sort=False):
        events = factors_by_code.get(str(code).upper(), [])
        g = g.copy()
        anchor = str(asof)[:10] if asof else g["date"].iloc[-1]
        if events:
            mult = g["date"].map(lambda d: factor_multiplier(
                [e for e in events if e[0] <= anchor], d))
            for c in OHLC:
                if c in g.columns:
                    g[c] = pd.to_numeric(g[c], errors="coerce").astype(float) * mult.values
        out.append(g)
    return pd.concat(out, ignore_index=True) if out else df


def seed_from_ledger(version=None, force=False) -> dict:
    """用 R391 的 A 方案台账灌因子（source='reanchor'）；返回 save_factors 的结果"""
    if not LEDGER.exists():
        return {"inserted": 0, "ignored": 0, "version": version, "checksum": "",
                "error": "台账不存在：%s" % LEDGER}
    con = sqlite3.connect("file:%s?mode=ro" % LEDGER.as_posix(), uri=True, timeout=30)
    rows = con.execute("SELECT code, ex_date, k FROM reanchor_log").fetchall()
    con.close()
    if not rows:
        return {"inserted": 0, "ignored": 0, "version": version, "checksum": "",
                "error": "台账为空"}
    version = version or ("ledger_" + datetime.now().strftime("%Y%m%dT%H%M%S"))
    return save_factors(rows, version=version, source="reanchor", force=force)


def build_from_raw(since="2016-01-01", codes=None, version=None, force=False,
                   use_valuation=True) -> dict:
    """用**除权公式 + 不复权前收**复算因子（2016 起；`use_valuation=True` 时用
    `valuation.db::valuation_daily.close` 补 2006~2015 的前收缺口）。

    公式（交易所除权参考价，保留 2 位小数）：
        ref = round((P_prev - D + R*P_r) / (1 + B + R), 2)      k = ref / P_prev
      D=fenhong/10、B=songzhuangu/10、R=peigu/10、P_r=peigujia、P_prev=**不复权**前收。

    ★前收的两个来源（优先级）：
      ① `bars.db::daily_bar(adjust='none')` —— 2016 起连续；
      ② `valuation.db::valuation_daily.close` —— **2006-01-04 起**，实测与 bars.none
         重叠日**逐值相等**（2016-01-04：000001 11.33=11.33、600519 210.02=210.02）
         ⇒ 是**不复权 close**，可作 2006~2015 的前收来源（只有 close，无 OHLC）。
      两个都拿不到（1990~2005）⇒ 跳过并计数，**不猜**。
    """
    import bisect

    version = version or ("div_" + datetime.now().strftime("%Y%m%dT%H%M%S"))
    if not BARS.exists():
        return {"error": "bars.db 不存在", "version": version}
    div = _CACHE / "stock_dividend.db"
    if not div.exists():
        return {"error": "stock_dividend.db 不存在", "version": version}
    b = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=30)
    d = sqlite3.connect("file:%s?mode=ro" % div.as_posix(), uri=True, timeout=30)
    v = None
    if use_valuation and VALUATION.exists():
        v = sqlite3.connect("file:%s?mode=ro" % VALUATION.as_posix(), uri=True, timeout=30)
    ev = d.execute("SELECT code, date, fenhong, songzhuangu, peigu, peigujia FROM dividend "
                   "WHERE category=1 AND date>=? ORDER BY date", (since,)).fetchall()
    d.close()
    raw_codes = sorted({e[0] for e in ev})
    cmap = {}
    for rc in raw_codes:
        if "." in rc:
            cmap[rc] = rc
            continue
        hit = b.execute("SELECT code FROM daily_bar WHERE code IN (?,?,?) AND adjust='qfq' "
                        "LIMIT 1", (rc + ".SZ", rc + ".SH", rc + ".BJ")).fetchone()
        cmap[rc] = hit[0] if hit else None
    by_code = {}
    for c, dt_, fh, sz, pg, pj in ev:
        code = cmap.get(c)
        if code:
            by_code.setdefault(code, []).append((str(dt_)[:10], fh, sz, pg, pj))
    if codes:
        want = {str(x).upper() for x in codes}
        by_code = {c: v_ for c, v_ in by_code.items() if c.upper() in want}
    rows_raw, rows_val = [], []
    n_skip = 0
    for code, items in by_code.items():
        raws = b.execute("SELECT date, close FROM daily_bar WHERE code=? AND adjust='none' "
                         "ORDER BY date", (code,)).fetchall()
        rdates = [r[0] for r in raws]
        rclose = [r[1] for r in raws]
        vdates, vclose = [], []
        if v is not None and any(it[0] < "2016-01-01" for it in items):
            vv = v.execute("SELECT date, close FROM valuation_daily WHERE code=? AND date<? "
                           "ORDER BY date", (code, "2016-01-01")).fetchall()
            vdates = [x[0] for x in vv]
            vclose = [x[1] for x in vv]
        for ex, fh, sz, pg, pj in sorted(items):
            p, from_val = None, False
            i = bisect.bisect_left(rdates, ex)
            if i > 0 and rclose[i - 1]:
                p = rclose[i - 1]
            else:
                j = bisect.bisect_left(vdates, ex)
                if j > 0 and vclose[j - 1]:
                    p, from_val = vclose[j - 1], True
            if not p or p <= 0:
                n_skip += 1
                continue
            cash = float(fh or 0) / 10.0
            bonus = float(sz or 0) / 10.0
            rights = float(pg or 0) / 10.0
            rprice = float(pj or 0)
            denom = 1.0 + bonus + rights
            ref = round((float(p) - cash + rights * rprice) / denom, 2)
            if ref <= 0:
                n_skip += 1
                continue
            k = ref / float(p)
            if not (0.05 <= k <= 20.0):
                n_skip += 1
                continue
            (rows_val if from_val else rows_raw).append((code, ex, k))
    b.close()
    if v is not None:
        v.close()
    res = save_factors(rows_raw, version=version + "_raw", source="dividend_formula",
                       force=force)
    res2 = save_factors(rows_val, version=version + "_val",
                        source="dividend_formula+valuation", force=force)
    res.update(events=len(ev), codes=len(by_code), since=since, skipped=n_skip,
               inserted=res["inserted"] + res2["inserted"],
               inserted_raw=res["inserted"], inserted_valuation=res2["inserted"],
               checksum=res2.get("checksum") or res.get("checksum"))
    return res


def coverage_report() -> dict:
    """C 的**硬前置**实测：多少只有因子 / 多少只有不复权历史 / 不复权起点。"""
    out = {"codes_with_factors": 0, "factor_rows": 0, "factor_min": "", "factor_max": ""}
    if DB.exists():
        con = _con(ro=True)
        try:
            out["factor_rows"] = con.execute(
                "SELECT COUNT(*) FROM adjustment_factors").fetchone()[0]
            out["codes_with_factors"] = con.execute(
                "SELECT COUNT(DISTINCT code) FROM adjustment_factors").fetchone()[0]
            mn, mx = con.execute(
                "SELECT MIN(effective_date), MAX(effective_date) FROM adjustment_factors").fetchone()
            out["factor_min"], out["factor_max"] = mn or "", mx or ""
        finally:
            con.close()
    if BARS.exists():
        con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=30)
        try:
            n, mn, mx = con.execute(
                "SELECT COUNT(DISTINCT code), MIN(date), MAX(date) FROM daily_bar "
                "WHERE adjust='none'").fetchone()
            out.update(none_codes=int(n or 0), none_min=mn or "", none_max=mx or "")
            total = con.execute(
                "SELECT COUNT(DISTINCT code) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
            out["qfq_codes"] = int(total or 0)
        finally:
            con.close()
    if DB.exists():
        con = _con(ro=True)
        try:
            out["pre2016_factor_rows"] = con.execute(
                "SELECT COUNT(*) FROM adjustment_factors WHERE effective_date<'2016-01-01'"
            ).fetchone()[0]
            out["pre2016_factor_codes"] = con.execute(
                "SELECT COUNT(DISTINCT code) FROM adjustment_factors "
                "WHERE effective_date<'2016-01-01'").fetchone()[0]
            out["sources"] = dict(con.execute(
                "SELECT source, COUNT(*) FROM adjustment_factors GROUP BY source").fetchall())
        finally:
            con.close()
    out["c_ready"] = bool(out.get("none_codes", 0) and out["codes_with_factors"])
    return out


# ──────────────────────────────────────────────────────────────
def selftest() -> list:
    import tempfile

    import pandas as pd

    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "af.db"
        con = _con(db)
        try:
            ensure_schema(con)
            con.execute("INSERT OR IGNORE INTO adjustment_factors "
                        "(code, effective_date, adjustment_type, factor, factor_version, "
                        "checksum, source) VALUES ('Z.SH','1990-01-01','qfq',1.0,'seed','-','selftest')")
            rows = [("000001.SZ", "2026-09-24", 0.9784482759), ("600519.SH", "2026-06-20", 0.99)]
            r1 = save_factors(rows, "v1", "test", con=con)
            chk("① 首次写入 inserted=2", r1["inserted"] == 2 and r1["ignored"] == 0, r1)
            r2 = save_factors([rows[0]], "v2", "test", con=con)
            chk("② 默认 DO NOTHING（不覆盖）⇒ inserted=0",
            r2["inserted"] == 0 and r2["ignored"] == 1, r2)
            r3 = save_factors([("000001.SZ", "2026-09-24", 0.5)], "v3", "test", force=True, con=con)
            k = con.execute("SELECT factor, factor_version FROM adjustment_factors "
                        "WHERE code='000001.SZ'").fetchone()
            chk("③ force=True 才覆盖", r3["inserted"] == 0 and abs(k[0] - 0.5) < 1e-12
            and k[1] == "v3", {"inserted": r3["inserted"], "row": k})
            chk("④ checksum 稳定且随内容变化",
            checksum_of(rows) == checksum_of(list(reversed(rows)))
            and checksum_of(rows) != checksum_of(rows + [("X", "d", 1.0)]))
            con.close()

            # ⑤ derive：raw × 累计因子 == 期望（含 asof/PIT）
            f = {"A.SH": [("2026-01-05", 0.5)]}
            raw = pd.DataFrame({"code": ["A.SH", "A.SH"], "date": ["2026-01-02", "2026-01-06"],
                            "open": [10.0, 10.0], "high": [10.0, 10.0],
                            "low": [10.0, 10.0], "close": [20.0, 10.0]})
            d1 = derive_qfq(raw, f)                       # 锚定末行
            chk("⑤ derive 锚定末行：事件前 ×0.5 / 事件后不变",
            abs(d1["close"].iloc[0] - 10.0) < 1e-9 and abs(d1["close"].iloc[1] - 10.0) < 1e-9,
            d1["close"].tolist())
            d2 = derive_qfq(raw, f, asof="2026-01-02")    # PIT：除权尚未发生
            chk("⑥ PIT(asof=事件前)：事件前价格不被改写",
            abs(d2["close"].iloc[0] - 20.0) < 1e-9, d2["close"].tolist())
            chk("⑦ factor_multiplier 只乘 e>date",
            factor_multiplier([("2026-01-05", 0.5)], "2026-01-02") == 0.5
            and factor_multiplier([("2026-01-05", 0.5)], "2026-01-05") == 1.0)
        finally:
            con.close()
    return out


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="复权因子表（C 方案数据契约）")
    ap.add_argument("--seed-from-ledger", action="store_true", help="用 R391 台账灌因子")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--build-from-raw", action="store_true",
                    help="用不复权价+preclose 复算 2016+ 全历史因子")
    ap.add_argument("--since", default="2016-01-01")
    ap.add_argument("--no-valuation", action="store_true",
                    help="不用 valuation.db 的 2006~2015 不复权 close 补前收")
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.seed_from_ledger:
        print(json.dumps(seed_from_ledger(force=a.force), ensure_ascii=False))
        return 0
    if a.build_from_raw:
        print(json.dumps(build_from_raw(since=a.since, force=a.force,
                                        use_valuation=not a.no_valuation),
                         ensure_ascii=False))
        return 0
    if a.coverage:
        print(json.dumps(coverage_report(), ensure_ascii=False, indent=1))
        return 0
    tests = selftest()
    bad = 0
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())

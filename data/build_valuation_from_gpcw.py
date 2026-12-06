# -*- coding: utf-8 -*-
"""data/build_valuation_from_gpcw.py — 用**通达信 gpcw 财务包 + 通达信未复权日线**重建估值（PB/PE 全历史），
★2026-10-02 取代此前的 adata 版（adata `basic_eps` 有缺期，PE 每票只能算 0~342 天）。

两把尺子（都来自通达信，**同一口径内部自洽**）：
  · 财务：`finance_gpcw.db::gpcw`（148 期，1989-12-31 起，`eps_basic`/`bps`/`roe`/`total_share` **100% 非空**）
  · 价格：`vipdoc/{sh,sz,bj}/lday/*.day`（**未复权**，与 bars.db 的 `adjust='none'` 重叠期差值 **0.0000**）

公式：
  PB = 未复权收盘 / BPS（最近已公告报告期）
  PE_TTM = 未复权收盘 / TTM_EPS；TTM（季度累计口径）= 本期累计 + 上年年报 − 上年同期累计

★PIT（防前视）——`gpcw` **只给报告期、没有公告日**，故按两级取"可用日"：
  1. 若 `financials_ts.ann_date` 有该 (code, 报告期) 的**权威公告日** → 用它（本作业刚修好那 5.7 万行错位）；
  2. 否则用**法定披露截止日的保守滞后**（一季报 4-30、半年报 8-31、三季报 10-31、年报次年 4-30），
     每行都记 `pit_method` 以便区分，**不把两种混为一谈**。

产出：`data/cache/valuation_derived.db`
  · `valuation_gpcw(date, code, close, pe_ttm, pb_mrq, report_date, avail_date, pit_method, source, built_at)`
  · `_validate_gpcw(code, n_pe, n_pb, pe_med_ratio, pe_max_dev, pb_med_ratio, pb_max_dev, at)`
"""
from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys
import time
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

warnings.filterwarnings("ignore")

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
GPCW = CACHE / "finance_gpcw.db"
FIN = CACHE / "finance_ts.db"
VAL = CACHE / "valuation.db"
OUT = CACHE / "valuation_derived.db"
# ★R45：同级目录兜底（原硬编码搬家前的旧根）
TDX_ROOT = Path(os.environ.get("DSHQ_TDX_VIPDOC") or (BASE.parent / "datatool" / "data" / "vipdoc"))
SOURCE = "tdx:gpcw+tdx:day"
PROGRESS = BASE / "logs" / "valuation_gpcw_progress.json"

MKT_PREFIX = (("sh", "6"), ("sh", "9"), ("sh", "5"), ("sz", "0"), ("sz", "3"),
              ("bj", "4"), ("bj", "8"), ("bj", "92"))
# 法定披露截止日的保守滞后（月-日）：报告期 → 可用日
LEGAL = {"0331": (0, 4, 30), "0630": (0, 8, 31), "0930": (0, 10, 31), "1231": (1, 4, 30)}


def _ro(p: Path):
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=300)


def load_gpcw(code6: str):
    """该票的 gpcw 财务序列（按期升序）：[(报告期YYYYMMDD, eps_basic, bps)]。"""
    con = _ro(GPCW)
    try:
        rows = list(con.execute("SELECT report_date, eps_basic, bps FROM gpcw WHERE code=? ORDER BY report_date",
                                (code6,)))
    finally:
        con.close()
    return rows


def load_ann(code_full: str) -> dict:
    """该票的权威公告日：{报告期(YYYYMMDD): 公告日(YYYY-MM-DD)}（来自 business 修复后的 financials_ts）。"""
    if not FIN.exists():
        return {}
    con = _ro(FIN)
    try:
        out = {}
        for ed, ad in con.execute("SELECT end_date, ann_date FROM financials_ts WHERE code=? "
                                  "AND ann_date IS NOT NULL", (code_full,)):
            if not ed or not ad:
                continue
            d = str(ed).replace("-", "")[:8]
            a = str(ad)[:10]
            if len(d) == 8 and a[:4].isdigit():
                cur = out.get(d)
                if cur is None or a < cur:
                    out[d] = a                      # 取最早公告日（防重述覆盖）
        return out
    except Exception:                                                  # noqa: BLE001
        return {}
    finally:
        con.close()


def avail_date(rd: str, ann: dict) -> tuple:
    """报告期 → (可用日 ISO, pit 方法)。"""
    if rd in ann:
        return ann[rd], "ann_date"
    mmdd = rd[4:]
    y, m, d = int(rd[:4]), int(rd[4:6]), int(rd[6:8])
    if mmdd in LEGAL:
        dy, dm, dd = LEGAL[mmdd]
        try:
            base = datetime(y + dy, dm, dd)
        except ValueError:
            return "", "none"
        return base.strftime("%Y-%m-%d"), "lag_rule"
    # 非标准报告期（如特殊披露）：保守 +180 天
    return (datetime(y, m, d) + timedelta(days=180)).strftime("%Y-%m-%d"), "lag_rule"


def prepare(rows, ann):
    """构造 [(rd, avail, method, eps, bps)] 并只保留有值的。"""
    out = []
    for rd, eps, bps in rows:
        rd = str(rd)
        av, method = avail_date(rd, ann)
        if not av:
            continue
        out.append((rd, av, method, eps, bps))
    return out


def ttm_and_bps(recs, day: str):
    """截至 day **已可获取**的最新一期 → (TTM_EPS, BPS, 报告期, 可用日, 方法)。"""
    avail = [r for r in recs if r[1] <= day]
    if not avail:
        return None, None, None, None, None
    cur = avail[-1]
    rd, av, method, eps, bps = cur
    # BPS 取最近一个非空
    bps_use = next((r[4] for r in reversed(avail) if r[4] is not None), None)
    if eps is None:
        return None, bps_use, rd, av, method
    mmdd = rd[4:]
    if mmdd == "1231":
        return eps, bps_use, rd, av, method
    y = int(rd[:4])
    la = next((r for r in reversed(avail) if r[0] == "%d1231" % (y - 1) and r[3] is not None), None)
    ls = next((r for r in reversed(avail) if r[0] == "%d%s" % (y - 1, mmdd) and r[3] is not None), None)
    if la is None or ls is None:
        return None, bps_use, rd, av, method
    return eps + la[3] - ls[3], bps_use, rd, av, method


def tdx_prices(code6: str, start: str, end: str) -> dict:
    import struct
    for mk, pre in MKT_PREFIX:
        if not code6.startswith(pre):
            continue
        p = TDX_ROOT / mk / "lday" / ("%s%s.day" % (mk, code6))
        if not p.exists():
            continue
        out = {}
        with p.open("rb") as f:
            buf = f.read()
        for i in range(len(buf) // 32):
            d, _o, _h, _l, c, _a, _v, _r = struct.unpack("<IIIIIfII", buf[i * 32:(i + 1) * 32])
            ds = str(d)
            iso = "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:8])
            if start <= iso <= end:
                out[iso] = c / 100.0
        if out:
            return out
    return {}


def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS valuation_gpcw(
        date TEXT, code TEXT, close REAL, pe_ttm REAL, pb_mrq REAL, report_date TEXT,
        avail_date TEXT, pit_method TEXT, source TEXT, built_at TEXT, PRIMARY KEY(date, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_vg_code ON valuation_gpcw(code, date)")
    con.execute("""CREATE TABLE IF NOT EXISTS _validate_gpcw(
        code TEXT PRIMARY KEY, n_pe INTEGER, n_pb INTEGER, pe_med_ratio REAL, pe_max_dev REAL,
        pb_med_ratio REAL, pb_max_dev REAL, at TEXT)""")


def one(code_full: str, start: str, end: str) -> dict:
    code6 = code_full.split(".")[0]
    rows = load_gpcw(code6)
    if not rows:
        return {"code": code_full, "rows": 0, "pe": 0, "pb": 0, "err": "gpcw 无该票财务"}
    ann = load_ann(code_full)
    recs = prepare(rows, ann)
    if not recs:
        return {"code": code_full, "rows": 0, "pe": 0, "pb": 0, "err": "gpcw 记录无可用日"}
    px = tdx_prices(code6, start, end)
    if not px:
        return {"code": code_full, "rows": 0, "pe": 0, "pb": 0, "err": "通达信无该票未复权日线"}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = []
    n_pe = n_pb = 0
    for d, close in sorted(px.items()):
        et, bps, rd, av, method = ttm_and_bps(recs, d)
        pe = (close / et) if (et and et > 0) else None
        pb = (close / bps) if (bps and bps > 0) else None
        if pe is None and pb is None:
            continue
        n_pe += 1 if pe is not None else 0
        n_pb += 1 if pb is not None else 0
        payload.append((d, code_full, close, pe, pb, rd, av, method, SOURCE, now))
    con = sqlite3.connect(str(OUT), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    try:
        ensure(con)
        con.executemany("INSERT OR REPLACE INTO valuation_gpcw VALUES (?,?,?,?,?,?,?,?,?,?)", payload)
        con.commit()
    finally:
        con.close()
    # 与 baostock 重叠期验证（2016+）：跨库 join 必须 ATTACH
    pe_r, pb_r = [], []
    try:
        cv = sqlite3.connect(str(OUT), timeout=180)
        try:
            cv.execute("ATTACH DATABASE ? AS bv", (str(VAL),))
            q = cv.execute("""SELECT t.pe_ttm, t.pb_mrq, b.pe_ttm, b.pb_mrq FROM valuation_gpcw t
                              JOIN bv.valuation_daily b ON b.date=t.date AND b.code=t.code
                              WHERE t.code=? AND b.date>='2016-01-01'""", (code_full,)).fetchall()
        finally:
            cv.close()
        for pd_, pbd, pv, bv in q:
            if pd_ and pv:
                pe_r.append(float(pd_) / float(pv))
            if pbd and bv:
                pb_r.append(float(pbd) / float(bv))
    except Exception as e:                                             # noqa: BLE001
        print("[验证失败] %s: %s" % (code_full, str(e)[:90]), flush=True)
    if pe_r or pb_r:
        con = sqlite3.connect(str(OUT), timeout=180)
        try:
            ensure(con)
            con.execute("INSERT OR REPLACE INTO _validate_gpcw VALUES (?,?,?,?,?,?,?,?)",
                        (code_full, len(pe_r), len(pb_r),
                         median(pe_r) if pe_r else None, max(abs(x - 1) for x in pe_r) if pe_r else None,
                         median(pb_r) if pb_r else None, max(abs(x - 1) for x in pb_r) if pb_r else None, now))
            con.commit()
        finally:
            con.close()
    return {"code": code_full, "rows": len(payload), "pe": n_pe, "pb": n_pb, "err": ""}


def targets(refill: bool, limit: int = 0) -> list:
    sys.path.insert(0, str(BASE))
    from data.sync_astock_data import universe
    codes = [c for c in universe(6000)]
    v = _ro(VAL)
    try:
        have = {r[0]: r[1] for r in v.execute("SELECT code, MIN(date) FROM valuation_daily GROUP BY code")}
    finally:
        v.close()
    b = _ro(CACHE / "bars.db")
    try:
        bmin = {r[0]: r[1] for r in b.execute("SELECT code, MIN(date) FROM daily_bar WHERE adjust='qfq' GROUP BY code")}
    finally:
        b.close()
    out = [c for c in codes if c not in have]
    if refill:
        out += [c for c in codes if c in have and c in bmin and have[c] > bmin[c]]
    out = [c for c in out if not c.startswith("BJ.")]
    return out[:limit] if limit else out


def status():
    if not OUT.exists():
        print("[状态] 尚未产出"); return
    con = _ro(OUT)
    try:
        try:
            n, c, mn, mx = con.execute("SELECT COUNT(*), COUNT(DISTINCT code), MIN(date), MAX(date) "
                                       "FROM valuation_gpcw").fetchone()
        except sqlite3.OperationalError:
            print("[状态] valuation_gpcw 尚不存在"); return
        pe, pb = con.execute("SELECT COUNT(pe_ttm), COUNT(pb_mrq) FROM valuation_gpcw").fetchone()
        pre = con.execute("SELECT COUNT(*) FROM valuation_gpcw WHERE date<'2016-01-01'").fetchone()[0]
        print("[状态] valuation_gpcw 行=%d 票=%d %s → %s；PE 非空=%d PB 非空=%d；其中 2016 前=%d"
              % (n, c, mn, mx, pe, pb, pre))
        try:
            v = con.execute("SELECT COUNT(*), AVG(pb_med_ratio), AVG(pe_med_ratio), "
                            "MAX(pb_max_dev), MAX(pe_max_dev) FROM _validate_gpcw").fetchone()
            print("[验证] 与 baostock 重叠期已验票=%d；PB 中位比均值=%s；PE 中位比均值=%s；"
                  "PB 最大偏差=%s；PE 最大偏差=%s" % v)
        except sqlite3.OperationalError:
            pass
        print("[PIT ] 方法分布:", con.execute("SELECT pit_method, COUNT(*) FROM valuation_gpcw "
                                              "GROUP BY pit_method").fetchall())
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="用通达信 gpcw + 本地未复权日线重建估值（PB/PE 全历史）")
    ap.add_argument("--codes", default="")
    ap.add_argument("--missing-only", action="store_true")
    ap.add_argument("--refill-partial", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", default="1991-01-01")
    ap.add_argument("--end", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--sleep", type=float, default=0.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()

    if args.reset:
        if OUT.exists():
            con = sqlite3.connect(str(OUT), timeout=180)
            try:
                ensure(con)
                con.execute("DELETE FROM valuation_gpcw")
                con.execute("DELETE FROM _validate_gpcw")
                con.commit()
            finally:
                con.close()
        if PROGRESS.exists():
            PROGRESS.unlink()
        print("[重置] 已清空 valuation_gpcw / _validate_gpcw 与进度")
    if args.status:
        status(); return 0

    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    elif args.missing_only or args.refill_partial:
        codes = targets(args.refill_partial, args.limit)
        print("[目标] 待补票数 = %d" % len(codes))
    else:
        print("[提示] 用 --codes 或 --missing-only/--refill-partial 指定范围"); return 0
    if args.dry_run:
        print("[演练] 前 20 只:", codes[:20]); return 0

    prog = {"done": [], "rows": 0}
    if PROGRESS.exists():
        try:
            import json
            prog.update(json.loads(PROGRESS.read_text(encoding="utf-8")))
        except Exception:                                              # noqa: BLE001
            pass
    done = set(prog.get("done") or [])
    todo = [c for c in codes if c not in done]
    print("[续跑] 已完成 %d 只，本次待跑 %d 只" % (len(done), len(todo)))
    import json
    t0, ok = time.time(), 0
    for i, code in enumerate(todo, 1):
        try:
            r = one(code, args.start, args.end)
            if r["rows"]:
                prog["done"] = sorted(set(prog.get("done") or []) | {code})
                prog["rows"] = int(prog.get("rows") or 0) + r["rows"]
                ok += 1
            else:
                print("[跳过] %s：%s" % (code, r.get("err")), flush=True)
        except Exception as e:                                         # noqa: BLE001
            print("[失败] %s: %s: %s" % (code, type(e).__name__, str(e)[:80]), flush=True)
        if i % 25 == 0 or i == len(todo):
            PROGRESS.parent.mkdir(parents=True, exist_ok=True)
            PROGRESS.write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
            el = time.time() - t0
            print("[%d/%d] 成功 %d；%.1f 分钟，预计还需 %.1f 分钟"
                  % (i, len(todo), ok, el / 60, (len(todo) - i) * (el / i) / 60), flush=True)
        if args.sleep:
            time.sleep(args.sleep)
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS.write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
    print("[完成] 本次成功 %d 只，累计 %d 行" % (ok, prog["rows"]))
    status()
    return 0


if __name__ == "__main__":
    sys.exit(main())

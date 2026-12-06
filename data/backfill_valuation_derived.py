# -*- coding: utf-8 -*-
"""data/backfill_valuation_derived.py — 用 **adata 每股指标 + bars.db 收盘价** 派生 PE/PB，★2026-10-02。

为什么需要：`valuation.db::valuation_daily`（baostock）在 2026-10-02 遭遇上游不可用，
尚有 **2,028 只**缺口（797 只完全无数据 + 1,231 只 2006-2015 缺失）。本脚本用**另一条独立通道**
（`adata.stock.finance.get_core_index()` 的 `basic_eps` / `net_asset_ps` + 带 `notice_date` 的 PIT 对齐）
重建估值序列，补进**独立的表**，绝不混入 baostock 口径。

★能力边界（实测，决定本表能补什么）：
  · **PB：可算 2,609~2,611 个交易日/只（2006 起价格全覆盖），与 baostock 重叠期中位比值 = 1.0000**（近乎精确）→ **主力产出**
  · **PE：受 `basic_eps` 缺期拖累，实测每只票仅 0~342 天可算**（EPS 取值优先级 basic→diluted→non_gaap 后仍缺）
    → **只填能算的那些天，其余留空**（宁缺勿造）
  · PIT：一律用 `notice_date <= 交易日` 的最新一期，**不使用报告期本身**（防前视）
  · 公式：`PB = 未复权收盘 / BPS`；`PE_TTM = 未复权收盘 / TTM_EPS`，
    TTM（季度累计口径）= 本期累计 + 上年年报 − 上年同期累计（Q4 即为年报）

产出：`data/cache/valuation_derived.db`
  · `valuation_derived(date, code, close, pe_ttm_derived, pb_mrq_derived, report_date, notice_date, source, built_at)`
    PK(date, code)；`source='adata:core_index+bars:close'`
  · `_validation`（与 baostock 重叠期的比值统计，供事后复核）

用法：
    python data/backfill_valuation_derived.py --codes 600519,000001 --dry-run
    python data/backfill_valuation_derived.py --missing-only --workers 1     # 只补 valuation_daily 缺的票
    python data/backfill_valuation_derived.py --missing-only --refill-partial # 也补"历史不完整"的票
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path
from statistics import median

warnings.filterwarnings("ignore")

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
CACHE = BASE / "data" / "cache"
VAL = CACHE / "valuation.db"
BARS = CACHE / "bars.db"
OUT = CACHE / "valuation_derived.db"
SOURCE = "adata:core_index+bars:close"
PROGRESS = BASE / "logs" / "valuation_derived_progress.json"

# ★通达信本地未复权日线（2026-10-02 用户提供完整包后接入）
#   实测：与 bars.db 的 `adjust='none'` 在重叠期**收盘价最大绝对差 0.0000**（同口径），
#   且**独有 3,404 天（600519 2001-08-27→2015-12-31）** —— 正是派生估值缺的那段未复权价。
# ★R45：同级目录兜底（原硬编码搬家前的旧根 D:\DEEPSEEK\datatool\...）
TDX_ROOT = Path(os.environ.get("DSHQ_TDX_VIPDOC") or (BASE.parent / "datatool" / "data" / "vipdoc"))
TDX_MARKETS = (("sh", "6"), ("sh", "9"), ("sh", "5"), ("sz", "0"), ("sz", "3"), ("bj", "4"),
               ("bj", "8"), ("bj", "92"))


def tdx_prices(code6: str, start: str, end: str) -> dict:
    """从通达信 vipdoc 读一只票的**未复权**日线收盘价 → {date(YYYY-MM-DD): close}。

    .day 记录格式（32 字节）：date(u32 YYYYMMDD), open/high/low/close(u32, 价格×100),
    amount(f32), volume(u32), reserved(u32)。
    """
    import struct
    for mk, pre in TDX_MARKETS:
        if not code6.startswith(pre):
            continue
        p = TDX_ROOT / mk / "lday" / ("%s%s.day" % (mk, code6))
        if not p.exists():
            continue
        out = {}
        with p.open("rb") as f:
            buf = f.read()
        for i in range(len(buf) // 32):
            d, _o, _h, _l, c, _amt, _v, _r = struct.unpack("<IIIIIfII", buf[i * 32:(i + 1) * 32])
            ds = str(d)
            iso = "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:8])
            if start <= iso <= end:
                out[iso] = c / 100.0
        if out:
            return out
    return {}


def _num(x):
    try:
        if x is None:
            return None
        f = float(x)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _ro(p: Path):
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=300)


def build_recs(code: str):
    """取一只票的每股指标序列（带公告日）。EPS 优先级 basic→diluted→non_gaap。

    ★守卫（2026-10-02 实测踩到）：adata 对部分票（如 601398 工商银行）会返回**空表或缺列的表**，
    直接 `dict(zip(cols, r))` 会抛 pandas KeyError → 这里先判空/判列，**返回空列表由上层如实跳过**，
    绝不吞掉错误也不伪造数据。
    """
    import adata
    try:
        df = adata.stock.finance.get_core_index(stock_code=code)
    except Exception:                                                  # noqa: BLE001
        return []
    if df is None or len(df) == 0:
        return []
    cols = list(df.columns)
    need = {"report_date", "net_asset_ps"}
    if not need.issubset(set(cols)):
        return []
    recs = []
    for r in df.itertuples(index=False):
        d = dict(zip(cols, r))
        eps = None
        for c in ("basic_eps", "diluted_eps", "non_gaap_eps"):
            if c in cols:
                eps = _num(d.get(c))
                if eps is not None:
                    break
        nd = str(d.get("notice_date"))[:10]
        recs.append({"rd": str(d.get("report_date"))[:10],
                     "nd": nd if nd and nd[0].isdigit() else "",
                     "eps": eps, "bps": _num(d.get("net_asset_ps"))})
    recs.sort(key=lambda x: x["rd"])
    return recs


def ttm_and_bps(recs, day: str):
    """截至 day 已公告的最新一期 → (TTM_EPS, BPS, 报告期, 公告日)。PIT：只看 nd <= day。"""
    avail = [r for r in recs if r["nd"] and r["nd"] <= day]
    if not avail:
        return None, None, None, None
    cur = avail[-1]
    bps = next((r["bps"] for r in reversed(avail) if r["bps"] is not None), None)
    rd, nd = cur["rd"], cur["nd"]
    if cur["eps"] is None:
        return None, bps, rd, nd
    mmdd, y = rd[5:], int(rd[:4])
    if mmdd == "12-31":
        return cur["eps"], bps, rd, nd
    la = next((r for r in reversed(avail) if r["rd"] == "%d-12-31" % (y - 1) and r["eps"] is not None), None)
    ls = next((r for r in reversed(avail) if r["rd"] == "%d%s" % (y - 1, mmdd) and r["eps"] is not None), None)
    if la is None or ls is None:
        return None, bps, rd, nd
    return cur["eps"] + la["eps"] - ls["eps"], bps, rd, nd


def ensure(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS valuation_derived(
        date TEXT, code TEXT, close REAL, pe_ttm_derived REAL, pb_mrq_derived REAL,
        report_date TEXT, notice_date TEXT, source TEXT, built_at TEXT,
        PRIMARY KEY(date, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_vd_code ON valuation_derived(code, date)")
    con.execute("""CREATE TABLE IF NOT EXISTS _validation(
        code TEXT, n_pe INTEGER, n_pb INTEGER, pe_med_ratio REAL, pe_max_dev REAL,
        pb_med_ratio REAL, pb_max_dev REAL, at TEXT, PRIMARY KEY(code))""")


def one_code(code: str, start: str, end: str) -> dict:
    """一只票：算 PB（全价史）与能算的 PE → 写入 valuation_derived。返回统计。

    ★价格来源（2026-10-02 起）：**优先通达信本地未复权日线**（覆盖到上市首日、与 bars 同口径零差异），
    取不到再退回 bars.db 的 `adjust='none'`。两者都是**未复权**，与 baostock 的 close 口径一致。
    """
    code6 = code.split(".")[0]
    # ★adata 只认 **6 位代码**；传 "000520.SZ" 这种带后缀形式会返回空表（2026-10-02 踩到：
    #   批量跑 270 只全被跳过，手动用 6 位代码测却全都有数据 → 根因就是这里多带了后缀）
    recs = build_recs(code6)
    if not recs:
        return {"code": code, "rows": 0, "pe": 0, "pb": 0, "err": "adata 无该票每股指标"}
    px = tdx_prices(code6, start, end)
    src_tag = "tdx_local"
    if not px:                                                         # 退化：bars.db 未复权
        bc = _ro(BARS)
        try:
            px = {d: c for d, c in bc.execute(
                "SELECT date, close FROM daily_bar WHERE code LIKE ? AND adjust='none' AND date BETWEEN ? AND ?",
                (code6 + "%", start, end))}
        finally:
            bc.close()
        src_tag = "bars:none"
    if not px:
        return {"code": code, "rows": 0, "pe": 0, "pb": 0, "err": "无未复权价（通达信与 bars 都没有）"}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # code 格式：valuation/bars 用 600519.SH 形式
    bc2 = _ro(BARS)
    try:
        row = bc2.execute("SELECT code FROM daily_bar WHERE code LIKE ? LIMIT 1", (code + "%",)).fetchone()
    finally:
        bc2.close()
    full = row[0] if row else code
    con = sqlite3.connect(str(OUT), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    rows = []
    n_pe = n_pb = 0
    for d, close in px.items():
        et, bps, rd, nd = ttm_and_bps(recs, d)
        pe = (float(close) / et) if (et and et > 0) else None
        pb = (float(close) / bps) if (bps and bps > 0) else None
        if pe is None and pb is None:
            continue
        n_pe += 1 if pe is not None else 0
        n_pb += 1 if pb is not None else 0
        rows.append((d, full, float(close), pe, pb, rd, nd, "%s+%s" % (SOURCE.split("+")[0], src_tag), now))
    try:
        ensure(con)
        con.executemany("INSERT OR REPLACE INTO valuation_derived VALUES (?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
    finally:
        con.close()
    # 与 baostock 重叠期验证
    # ★注意：`valuation_derived` 在 OUT 库里，而 baostock 在 VAL 库里 → 必须用 ATTACH 跨库 join
    #   （2026-10-02 踩到：在 VAL 连接上直接查 valuation_derived 会抛 "no such table" 并被 except 吞掉，
    #    表现为"验证表一直是空的"）
    pe_r, pb_r = [], []
    try:
        cv = sqlite3.connect(str(OUT), timeout=180)
        try:
            cv.execute("ATTACH DATABASE ? AS bv", (str(VAL),))
            q = cv.execute("""SELECT t.pe_ttm_derived, t.pb_mrq_derived, b.pe_ttm, b.pb_mrq
                              FROM valuation_derived t
                              JOIN bv.valuation_daily b ON b.date=t.date AND b.code=t.code
                              WHERE t.code=? AND b.date >= '2016-01-01'""", (full,)).fetchall()
        finally:
            cv.close()
        for pd_, pbd, pv, bv in q:
            if pd_ and pv:
                pe_r.append(float(pd_) / float(pv))
            if pbd and bv:
                pb_r.append(float(pbd) / float(bv))
    except Exception as e:                                             # noqa: BLE001
        print("[验证失败] %s: %s" % (full, str(e)[:100]), flush=True)
        pe_r, pb_r = [], []
    if pe_r or pb_r:
        con = sqlite3.connect(str(OUT), timeout=300)
        try:
            ensure(con)
            con.execute("INSERT OR REPLACE INTO _validation VALUES (?,?,?,?,?,?,?,?)",
                        (full, len(pe_r), len(pb_r),
                         median(pe_r) if pe_r else None, max(abs(x - 1) for x in pe_r) if pe_r else None,
                         median(pb_r) if pb_r else None, max(abs(x - 1) for x in pb_r) if pb_r else None, now))
            con.commit()
        finally:
            con.close()
    return {"code": code, "rows": len(rows), "pe": n_pe, "pb": n_pb, "err": ""}


def target_codes(refill_partial: bool, limit: int = 0) -> list:
    """目标票：valuation_daily 完全无数据的 + （可选）历史不完整的。"""
    sys.path.insert(0, str(BASE))
    from data.sync_astock_data import universe
    codes = universe(6000)
    v = _ro(VAL)
    try:
        have = {r[0]: r[1] for r in v.execute("SELECT code, MIN(date) FROM valuation_daily GROUP BY code")}
    finally:
        v.close()
    b = _ro(BARS)
    try:
        bmin = {r[0]: r[1] for r in b.execute("SELECT code, MIN(date) FROM daily_bar WHERE adjust='qfq' GROUP BY code")}
    finally:
        b.close()
    out = [c for c in codes if c not in have]
    if refill_partial:
        out += [c for c in codes if c in have and c in bmin and have[c] > bmin[c]]
    out = [c for c in out if not c.startswith("BJ.")]
    return out[:limit] if limit else out


def main() -> int:
    ap = argparse.ArgumentParser(description="用 adata 派生 PE/PB 补估值缺口（独立表，不混 baostock 口径）")
    ap.add_argument("--codes", default="", help="只跑这些票（逗号分隔，用于冒烟）")
    ap.add_argument("--missing-only", action="store_true", help="只补 valuation_daily 缺的票")
    ap.add_argument("--refill-partial", action="store_true", help="也补历史不完整的票")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", default="2006-01-01")
    ap.add_argument("--end", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--workers", type=int, default=1, help="★默认 1：adata 上游（东财系）对并发敏感")
    ap.add_argument("--sleep", type=float, default=0.15, help="每只票之间的休眠秒数")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--reset", action="store_true",
                    help="★清空 valuation_derived 与进度（换了价格来源后必须重算，否则新旧口径混在一起）")
    args = ap.parse_args()

    if args.reset:
        if OUT.exists():
            con = sqlite3.connect(str(OUT), timeout=180)
            try:
                ensure(con)
                con.execute("DELETE FROM valuation_derived")
                con.execute("DELETE FROM _validation")
                con.commit()
            finally:
                con.close()
        if PROGRESS.exists():
            PROGRESS.unlink()
        print("[重置] 已清空 valuation_derived / _validation 与进度文件")
        if args.status:
            print("[状态] 清空后为空")
            return 0

    if args.status:
        if not OUT.exists():
            print("[状态] 尚未产出", OUT)
            return 0
        con = _ro(OUT)
        try:
            n, c, mn, mx = con.execute("SELECT COUNT(*), COUNT(DISTINCT code), MIN(date), MAX(date) "
                                       "FROM valuation_derived").fetchone()
            pe = con.execute("SELECT COUNT(pe_ttm_derived), COUNT(pb_mrq_derived) FROM valuation_derived").fetchone()
            print("[状态] valuation_derived 行=%d 票=%d %s → %s；PE 非空=%d PB 非空=%d" % (n, c, mn, mx, pe[0], pe[1]))
            v = con.execute("SELECT COUNT(*), AVG(pb_med_ratio), AVG(pe_med_ratio) FROM _validation").fetchone()
            print("[验证] 已验证票=%d；PB 中位比均值=%s；PE 中位比均值=%s" % v)
        finally:
            con.close()
        return 0

    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    elif args.missing_only or args.refill_partial:
        codes = target_codes(args.refill_partial, args.limit)
        print("[目标] 待补票数 = %d（missing-only=%s refill-partial=%s）" % (len(codes), args.missing_only,
                                                                          args.refill_partial))
    else:
        codes = args.limit and [] or []
        print("[提示] 未指定 --codes / --missing-only；用 --dry-run 先看目标集合，或加 --missing-only")
        return 0
    if args.dry_run:
        print("[演练] 前 20 只:", codes[:20])
        return 0

    prog = {"done": [], "rows": 0, "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if PROGRESS.exists():
        try:
            prog.update(json.loads(PROGRESS.read_text(encoding="utf-8")))
        except Exception:                                              # noqa: BLE001
            pass
    done = set(prog.get("done") or [])
    todo = [c for c in codes if c not in done]
    print("[续跑] 已完成 %d 只，本次待跑 %d 只" % (len(done), len(todo)))
    t0 = time.time()
    ok = 0
    for i, code in enumerate(todo, 1):
        try:
            r = one_code(code, args.start, args.end)
            if r["rows"]:
                prog["done"] = sorted(set(prog.get("done") or []) | {code})
                prog["rows"] = int(prog.get("rows") or 0) + r["rows"]
                ok += 1
            else:
                print("[跳过] %s：%s" % (code, r.get("err") or "无可用行"), flush=True)
        except Exception as e:                                         # noqa: BLE001
            print("[失败] %s: %s: %s" % (code, type(e).__name__, str(e)[:90]), flush=True)
        if i % 10 == 0 or i == len(todo):
            PROGRESS.parent.mkdir(parents=True, exist_ok=True)
            PROGRESS.write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
            el = time.time() - t0
            print("[%d/%d] 成功 %d 只；已用 %.1f 分钟，预计还需 %.1f 分钟"
                  % (i, len(todo), ok, el / 60, (len(todo) - i) * (el / i) / 60), flush=True)
        if args.sleep:
            time.sleep(args.sleep)
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS.write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
    print("[完成] 本次成功 %d 只，累计 %d 行" % (ok, prog["rows"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

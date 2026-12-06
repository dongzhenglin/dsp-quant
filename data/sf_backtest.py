# -*- coding: utf-8 -*-
r"""data/sf_backtest.py — 无幸存者偏差回测（universe 按 gpcw 各期真实存在股票）

■ 为什么
  之前回测的股票池是「当前快照里的股票」，退市股被排除 → 等权基准被抬高，策略看起来都跑输。
  本模块用 gpcw 各期文件反推「某只股票在该期是否存在」，构建时点股票池（含后来退市的）。

■ 数据
  - 存在性：gpcw 年报/季报期的股票代码集合（2015–2026）
  - 价格：vipdoc\*.day（不复权；除权日有噪声，仅用于相对比较）
  - 指数日历：sh000300.day

■ 口径
  调仓：每 hold 日，t 日收盘算因子 → t+1 开盘买 → t+1+hold 开盘卖
  成本：买 0.13% / 卖 0.18%
  基准：同一时点股票池的等权（同口径买卖、不计费）

■ 用法
  python -X utf8 -m data.sf_backtest --from 2016 --to 2026 --hold 5 --top 20 --json
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import gpcw as G  # noqa: E402

TDX = Path(r"C:\new_tdx64")
REC = struct.Struct("<iiiiifii")
COST_BUY, COST_SELL = 0.0013, 0.0018


INDEX = {"000300", "000905", "000852", "000016"}


def _mkt(code: str) -> str:
    c = str(code)[-6:]
    if c in INDEX:
        return "sh"
    # ★R797：北交所 920xxx 新代码段（与 data/datafeed.py::_thscode 同口径）
    if c.startswith("92"):
        return "bj"
    if c.startswith(("5", "6", "9")):
        return "sh"
    if c.startswith(("4", "8")):
        return "bj"
    return "sz"


def load_day(code: str) -> Optional[Dict[str, np.ndarray]]:
    c = str(code)[-6:]
    m = _mkt(c)
    p = TDX / "vipdoc" / m / "lday" / f"{m}{c}.day"
    try:
        raw = p.read_bytes()
    except OSError:
        return None
    n = len(raw) // 32
    if n < 30:
        return None
    dates = np.empty(n, dtype=np.int64)
    o = np.empty(n, dtype=np.float64)
    h = np.empty(n, dtype=np.float64)
    l = np.empty(n, dtype=np.float64)
    cl = np.empty(n, dtype=np.float64)
    for i in range(n):
        d, oo, hh, ll, cc, amt, vol, _ = REC.unpack_from(raw, i * 32)
        dates[i] = d
        o[i], h[i], l[i], cl[i] = oo / 100, hh / 100, ll / 100, cc / 100
    return {"dates": dates, "open": o, "high": h, "low": l, "close": cl}


def adjust_prices(v: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    """用「异常跳空」近似复权：|ret|>25% 视为除权，累计因子回乘，抹平假跌。"""
    cl = v["close"]
    factor = np.ones_like(cl)
    for i in range(1, len(cl)):
        prev, cur = cl[i - 1], cl[i]
        if prev > 0 and cur > 0:
            r = cur / prev - 1
            if r < -0.25 or r > 0.25:
                factor[:i] *= cur / prev
    out = dict(v)
    for k in ("open", "high", "low", "close"):
        out[k] = v[k] * factor
    return out


def tradable(v: Dict[str, np.ndarray], i: int) -> bool:
    """过滤一字板、涨停开盘、低价、无量。"""
    if i < 1 or i >= len(v["close"]):
        return False
    o, h, l, c, pc = v["open"][i], v["high"][i], v["low"][i], v["close"][i], v["close"][i - 1]
    if pc <= 0 or c <= 0 or o <= 0:
        return False
    if c < 2.0:
        return False
    if h <= l:                      # 一字板
        return False
    if o >= pc * 1.098 - 1e-6:      # 开盘涨停买不进
        return False
    return True


def load_annual(years: int = 12) -> Tuple[Dict[str, Dict[str, Dict[str, float]]], List[Tuple[str, str]]]:
    """{year: {code: {eps,bps}}} + [(year, avail_date)]，PIT 用次年 4/30。"""
    ps = [p for p in G.periods() if p.endswith("1231")][-years:]
    out: Dict[str, Dict[str, Dict[str, float]]] = {}
    avail: List[Tuple[str, str]] = []
    for p in ps:
        data = G.read_period(p)
        y = p[:4]
        out[y] = {c: {"eps": v["eps"], "bps": v["bps"]} for c, v in data.items()}
        avail.append((y, f"{int(y) + 1}-04-30"))
    return out, avail


def spans() -> Dict[str, Tuple[str, str]]:
    """{code: (first_period, last_period)} —— 用 gpcw 各期存在性推断上市区间。"""
    ps = [p for p in G.periods()]
    first: Dict[str, str] = {}
    last: Dict[str, str] = {}
    for p in ps:
        data = G.read_period(p)
        for c in data:
            first.setdefault(c, p)
            last[c] = p
    return {c: (first[c], last[c]) for c in first}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="无幸存者偏差回测")
    ap.add_argument("--from", dest="frm", type=int, default=2016)
    ap.add_argument("--to", dest="to", type=int, default=2026)
    ap.add_argument("--hold", type=int, default=5)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = {"ok": True, "from": a.frm, "to": a.to, "hold": a.hold, "top": a.top}
    # 1) 股票池区间
    sp = spans()
    out["universeTotal"] = len(sp)
    annual, avail = load_annual(12)
    out["annualPeriods"] = [a[0] for a in avail]
    # 2) 价格数据（只加载存在过的代码，内存约几百 MB）
    prices: Dict[str, Dict[str, np.ndarray]] = {}
    for c in list(sp):
        d = load_day(c)
        if d:
            prices[c] = adjust_prices(d)
    out["priceLoaded"] = len(prices)
    # 3) 指数日历
    idx = load_day("000300")
    if not idx:
        print(json.dumps({**out, "ok": False, "error": "缺少 sh000300.day"}))
        return 1
    cal = [int(x) for x in idx["dates"]]
    lo, hi = a.frm * 10000, a.to * 10000 + 1231
    idx_pos = [i for i, d in enumerate(cal) if lo <= d <= hi]
    # 行业（当前口径，用于中性化；行业漂移是已知近似）
    industry: Dict[str, str] = {}
    try:
        from data import strategies as _S
        for r in _S.snapshot():
            industry[str(r.get("code"))] = str(r.get("board") or "")
    except Exception:
        pass

    # 4) 每只股票的日期索引（便于对齐）
    di = {c: {int(d): i for i, d in enumerate(v["dates"])} for c, v in prices.items()}
    periods: List[Dict[str, float]] = []
    for k in range(60, len(idx_pos) - a.hold - 2, a.hold):
        ti = idx_pos[k]
        d = cal[ti]
        # 时点股票池：gpcw 有该票、最后出现期 >= 当日、且当日有价格
        active = []
        for c, v in prices.items():
            last_p = sp[c][1]
            if last_p < str(d):
                continue
            i = di[c].get(d)
            if i is None or i < 61 or i + a.hold + 1 >= len(v["close"]):
                continue
            if not tradable(v, i) or not tradable(v, i + 1 + a.hold):
                continue
            active.append((c, i))
        if len(active) < 150:
            continue
        F = {}
        for c, i in active:
            cl = prices[c]["close"]
            if cl[i] <= 0:
                continue
            rets = np.diff(cl[i - 60:i + 1]) / cl[i - 60:i]
            ma20 = float(cl[i - 19:i + 1].mean())
            sd20 = float(cl[i - 19:i + 1].std())
            # PIT 年报（次年 4/30 可用）
            dstr = f"{d // 10000:04d}-{d % 10000 // 100:02d}-{d % 100:02d}"
            use_y = None
            for y, av in avail:
                if av <= dstr:
                    use_y = y
            fin = (annual.get(use_y) or {}).get(c) if use_y else None
            pe = pb = None
            if fin and fin.get("eps") and fin.get("bps"):
                if fin["eps"] > 0:
                    pe = cl[i] / fin["eps"]
                if fin["bps"] > 0:
                    pb = cl[i] / fin["bps"]
            F[c] = (i, float(cl[i] / cl[i - 20] - 1), float(np.std(rets[-20:]) * 100),
                    (ma20 - cl[i]) / sd20 if sd20 > 0 else 0.0, pe, pb)
        if len(F) < 100:
            continue
        codes = list(F)
        boll = np.asarray([F[c][3] for c in codes])
        vol = np.asarray([F[c][2] for c in codes])
        mom = np.asarray([F[c][1] for c in codes])
        pe_arr = np.asarray([F[c][4] if (F[c][4] is not None and 0 < F[c][4] <= 40) else np.nan for c in codes])
        pb_arr = np.asarray([F[c][5] if (F[c][5] is not None and 0 < F[c][5] <= 6) else np.nan for c in codes])

        def z(x):
            sd = x.std()
            return np.zeros_like(x) if sd <= 1e-12 else np.clip((x - x.mean()) / sd, -3, 3)

        # 只保留有估值数据的股票（combo_nomom 需要 PE/PB）
        mask = ~(np.isnan(pe_arr) | np.isnan(pb_arr))
        if mask.sum() < 100:
            continue
        idx_ok = np.where(mask)[0]
        codes = [codes[j] for j in idx_ok]
        boll, vol, mom = boll[idx_ok], vol[idx_ok], mom[idx_ok]
        pe_arr, pb_arr = pe_arr[idx_ok], pb_arr[idx_ok]
        # 行业中性化：组内 z（组 <8 只退回全样本 z）
        def z_group(vals: np.ndarray, codes_list: List[str]) -> np.ndarray:
            out = z(vals).copy()
            groups: Dict[str, List[int]] = {}
            for j, cc in enumerate(codes_list):
                groups.setdefault(industry.get(cc, ""), []).append(j)
            for g, idxs in groups.items():
                if len(idxs) < 8:
                    continue
                sub = vals[idxs]
                sd = sub.std()
                if sd > 1e-12:
                    out[idxs] = np.clip((sub - sub.mean()) / sd, -3, 3)
            return out

        zb = z_group(boll, codes)
        zpe = z_group(pe_arr, codes)
        zpb = z_group(pb_arr, codes)
        zv = z_group(vol, codes)
        score = 0.35 * zb - 0.30 * zpe - 0.15 * zpb - 0.20 * zv
        order = np.argsort(-score)[: a.top]
        picks = [codes[j] for j in order]
        rets = []
        for c in picks:
            i = F[c][0]
            buy = prices[c]["open"][i + 1]
            sell = prices[c]["open"][i + 1 + a.hold]
            if buy > 0 and sell > 0:
                rets.append((sell * (1 - COST_SELL)) / (buy * (1 + COST_BUY)) - 1)
        bench = []
        for c in codes:
            i = F[c][0]
            buy = prices[c]["open"][i + 1]
            sell = prices[c]["open"][i + 1 + a.hold]
            if buy > 0 and sell > 0:
                bench.append(sell / buy - 1)
        if rets and bench:
            periods.append({"date": d, "ret": float(np.mean(rets)), "bench": float(np.mean(bench)),
                            "n": len(rets), "universe": len(codes)})
    if not periods:
        out.update(ok=False, error="没有有效调仓期")
    else:
        r = np.asarray([p["ret"] for p in periods])
        b = np.asarray([p["bench"] for p in periods])
        ex = r - b
        cum = np.cumprod(1 + r)
        peak = np.maximum.accumulate(cum)
        py = 244 / a.hold
        out.update({
            "periods": len(periods), "avgRet": round(float(r.mean()) * 100, 3),
            "avgBench": round(float(b.mean()) * 100, 3), "avgExcess": round(float(ex.mean()) * 100, 3),
            "hitRate": round(float((ex > 0).mean()) * 100, 1),
            "annRet": round(float(cum[-1] ** (py / len(r)) - 1) * 100, 2),
            "benchAnn": round(float(np.prod(1 + b) ** (py / len(b)) - 1) * 100, 2),
            "maxDD": round(float(np.min(cum / peak - 1)) * 100, 2),
            "avgUniverse": int(np.mean([p["universe"] for p in periods])),
            "firstDate": periods[0]["date"], "lastDate": periods[-1]["date"]})
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

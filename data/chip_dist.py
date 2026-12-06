# -*- coding: utf-8 -*-
r"""data/chip_dist.py — 筹码分布（CYQ）：移植自 myhhub/stock/instock/core/kline/cyq.py

■ 原版做什么
  取最近 N（默认 210）个交易日的 K 线，按每日换手率做衰减，把当日成交量按「三角形分布」
  摊到 [low, high] 价格区间（峰值在 avg=(O+H+L+C)/4），累计成筹码分布，
  再给出：获利比例、平均成本、90%/70% 成本区间与集中度。

■ 本移植的差异（必须说明）
  - 原版用换手率（turnover 字段，百分比）；DSH 的 .day 只有成交量，没有历史流通股本
  - 这里用 **总股本**（gpcw，季度粒度）估算换手 = volume / shares，并裁剪到 [0.01, 1]
  - 精度因子默认 150（价格网格），与原版一致

■ 用法
  python -X utf8 -m data.chip_dist --code 600519 --json
  python -X utf8 -m data.chip_dist --scan --limit 300 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


_SHARES_CACHE: Dict[str, Optional[float]] = {}
_ANNUAL: Dict[str, Any] = {}


def _shares(code: str) -> Optional[float]:
    """总股本（gpcw 最新年报）——带进程内缓存，避免反复解析 14MB 财报包。"""
    c6 = str(code)[-6:]
    if c6 in _SHARES_CACHE:
        return _SHARES_CACHE[c6]
    try:
        from data import gpcw as G
        if not _ANNUAL:
            ps = [p for p in G.periods() if p.endswith("1231")][-3:]
            for p in ps:
                _ANNUAL[p] = G.read_period(p)
        ps = sorted(_ANNUAL, reverse=True)
        for p in ps:
            d = _ANNUAL[p].get(c6)
            if d and d.get("shares"):
                _SHARES_CACHE[c6] = float(d["shares"])
                return _SHARES_CACHE[c6]
    except Exception:
        pass
    _SHARES_CACHE[c6] = None
    return None


def _bars(code: str, n: int = 260) -> Optional[Dict[str, np.ndarray]]:
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v or len(v["close"]) < 120:
        return None
    k = min(n, len(v["close"]))
    return {"open": v["open"][-k:], "high": v["high"][-k:], "low": v["low"][-k:],
            "close": v["close"][-k:], "volume": np.maximum(v.get("volume", np.zeros(k)), 1) if "volume" in v else np.ones(k),
            "dates": [int(x) for x in v["dates"][-k:]]}


def chip_series(code: str, days: int = 210, grid: int = 150) -> Optional[Dict[str, Any]]:
    """逐日筹码分布（从 days 个交易日起滚动），返回 profit_ratio / concentration90 / avg_cost 序列。"""
    b = _bars(code, max(days + 20, days))
    if not b:
        return None
    sh = _shares(code)
    if not sh or sh <= 0:
        return None
    hi, lo, cl, vol = b["high"], b["low"], b["close"], b["volume"]
    n = len(cl)
    # 价格网格：用全序列 min/max
    pmin, pmax = float(np.min(lo)), float(np.max(hi))
    if pmax <= pmin:
        return None
    acc = max(0.01, (pmax - pmin) / (grid - 1))
    prices = np.array([pmin + acc * i for i in range(grid)])
    chips = np.zeros(grid)
    pr = np.full(n, np.nan)
    conc = np.full(n, np.nan)
    avg = np.full(n, np.nan)
    for t in range(n):
        turn = float(vol[t]) / sh
        turn = min(1.0, max(0.01, turn))
        chips *= (1 - turn)
        h, l, c = float(hi[t]), float(lo[t]), float(cl[t])
        if h <= l:
            j = int((c - pmin) / acc)
            if 0 <= j < grid:
                chips[j] += turn
        else:
            # 三角形分布：峰值在 (h+l)/2，按价格到峰值的距离衰减
            mid = (h + l) / 2
            sel = (prices >= l) & (prices <= h)
            if sel.any():
                w = 1 - np.abs(prices[sel] - mid) / ((h - l) / 2)
                w = np.maximum(w, 0)
                tot = w.sum()
                if tot > 0:
                    chips[sel] += turn * w / tot
        total = chips.sum()
        if total > 0 and t >= days - 1:
            below = chips[prices <= c].sum()
            pr[t] = below / total
            cum = np.cumsum(chips) / total
            p10 = prices[np.searchsorted(cum, 0.10)]
            p90 = prices[np.searchsorted(cum, 0.90)]
            conc[t] = (p90 - p10) / (p90 + p10) if (p90 + p10) > 0 else np.nan
            avg[t] = float((chips * prices).sum() / total)
    return {"code": str(code)[-6:], "dates": b["dates"], "profit_ratio": pr,
            "concentration90": conc, "avg_cost": avg, "close": cl}


def latest(code: str) -> Dict[str, Any]:
    s = chip_series(code)
    if not s:
        return {"ok": False, "code": str(code)[-6:], "error": "无数据/无股本"}
    i = len(s["close"]) - 1
    return {"ok": True, "code": s["code"], "date": s["dates"][i], "close": round(float(s["close"][i]), 2),
            "profitRatio": round(float(s["profit_ratio"][i]), 4) if np.isfinite(s["profit_ratio"][i]) else None,
            "avgCost": round(float(s["avg_cost"][i]), 2) if np.isfinite(s["avg_cost"][i]) else None,
            "concentration90": round(float(s["concentration90"][i]), 4) if np.isfinite(s["concentration90"][i]) else None}


def scan(codes: List[str], top: int = 0) -> Dict[str, Any]:
    rows = []
    for c in codes:
        r = latest(c)
        if r.get("ok"):
            rows.append(r)
    rows.sort(key=lambda r: -(r.get("profitRatio") or 0))
    return {"ok": True, "scanned": len(codes), "valid": len(rows),
            "items": rows[:top] if top else rows,
            "note": "profitRatio=获利比例（筹码在现价以下的占比）；concentration90=90%成本区间集中度"}


def chip_series_full(code: str, grid: int = 150) -> Optional[Dict[str, Any]]:
    """全历史筹码序列（用于 IC 评测）：一次算完，按日期对齐。"""
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v or len(v["close"]) < 120:
        return None
    sh = _shares(code)
    if not sh or sh <= 0:
        return None
    hi, lo, cl, vol = v["high"], v["low"], v["close"], v.get("volume")
    if vol is None:
        vol = np.ones(len(cl))
    n = len(cl)
    pmin, pmax = float(np.min(lo)), float(np.max(hi))
    if pmax <= pmin:
        return None
    acc = max(0.01, (pmax - pmin) / (grid - 1))
    prices = np.array([pmin + acc * i for i in range(grid)])
    chips = np.zeros(grid)
    pr = np.full(n, np.nan)
    conc = np.full(n, np.nan)
    for t in range(n):
        turn = min(1.0, max(0.01, float(vol[t]) / sh))
        chips *= (1 - turn)
        h, l, c = float(hi[t]), float(lo[t]), float(cl[t])
        if h <= l:
            j = int((c - pmin) / acc)
            if 0 <= j < grid:
                chips[j] += turn
        else:
            mid = (h + l) / 2
            sel = (prices >= l) & (prices <= h)
            if sel.any():
                w = np.maximum(1 - np.abs(prices[sel] - mid) / ((h - l) / 2), 0)
                tot = w.sum()
                if tot > 0:
                    chips[sel] += turn * w / tot
        total = chips.sum()
        if total > 0 and t >= 59:
            pr[t] = chips[prices <= c].sum() / total
            cum = np.cumsum(chips) / total
            p10 = prices[np.searchsorted(cum, 0.10)]
            p90 = prices[np.searchsorted(cum, 0.90)]
            conc[t] = (p90 - p10) / (p90 + p10) if (p90 + p10) > 0 else np.nan
    return {"dates": [int(x) for x in v["dates"]], "close": cl, "profit_ratio": pr, "concentration90": conc}


def _rank(x: np.ndarray) -> np.ndarray:
    return np.argsort(np.argsort(x)).astype(float)


def ic_eval(codes: List[str], step: int = 5, horizon: int = 5) -> Dict[str, Any]:
    """筹码因子（获利比例 / 集中度）的前向 Rank IC。"""
    series = {}
    for c in codes:
        s = chip_series_full(c)
        if s:
            series[str(c)[-6:]] = s
    if not series:
        return {"ok": False, "error": "无可用筹码序列"}
    # 日期轴：以第一个序列的日期为准
    base = next(iter(series.values()))
    dates = base["dates"]
    # 对齐各 code 的索引
    idx = {c: {d: i for i, d in enumerate(s["dates"])} for c, s in series.items()}
    ics_pr, ics_cc = [], []
    rets_by_date = []
    for k in range(120, len(dates) - horizon - 1, step):
        d = dates[k]
        prs, ccs, fwds = [], [], []
        for c, s in series.items():
            i = idx[c].get(d)
            if i is None or i + horizon >= len(s["close"]):
                continue
            if not np.isfinite(s["profit_ratio"][i]) or not np.isfinite(s["concentration90"][i]):
                continue
            p0, p1 = s["close"][i], s["close"][i + horizon]
            if p0 <= 0:
                continue
            prs.append(s["profit_ratio"][i])
            ccs.append(s["concentration90"][i])
            fwds.append(p1 / p0 - 1)
        if len(prs) < 30:
            continue
        y = np.asarray(fwds)
        for arr, bucket in ((np.asarray(prs), ics_pr), (np.asarray(ccs), ics_cc)):
            ra, ry = _rank(arr), _rank(y)
            if ra.std() > 0 and ry.std() > 0:
                bucket.append(float(np.corrcoef(ra, ry)[0, 1]))
    def summ(x):
        if not x:
            return None
        a = np.asarray(x)
        return {"ic": round(float(a.mean()), 4), "icStd": round(float(a.std()), 4),
                "icir": round(float(a.mean() / a.std()), 3) if a.std() > 0 else None,
                "t": round(float(a.mean() / (a.std() / np.sqrt(len(a)))), 2) if a.std() > 0 else None,
                "periods": len(a)}
    return {"ok": True, "codes": len(series), "horizon": horizon,
            "profitRatio": summ(ics_pr), "concentration90": summ(ics_cc),
            "window": f"{dates[120]}-{dates[-1]}"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="筹码分布（CYQ 移植）")
    ap.add_argument("--code", default="")
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--ic", action="store_true")
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.ic:
        try:
            from data import strategies as S
            cs = [str(r.get("code"))[-6:] for r in S.snapshot()][: a.limit]
        except Exception:
            cs = []
        out = ic_eval(cs, a.step, a.horizon)
    elif a.code:
        out = latest(a.code)
    else:
        try:
            from data import strategies as S
            codes = [str(r.get("code"))[-6:] for r in S.snapshot()][: a.limit]
        except Exception:
            codes = []
        out = scan(codes, a.top)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

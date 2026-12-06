# -*- coding: utf-8 -*-
r"""data/classic_scan.py — 经典形态/策略扫描（移植自 myhhub/stock 的 core/strategy）

■ 移植来源与对应
  parking_apron.py      停机坪（涨停后 3 日缩量窄幅整理、收盘站上涨停价）
  breakthrough_platform 平台突破（60 日平台 + 放量突破）
  backtrace_ma250.py    回踩年线（MA250 上行 + 价格靠近年线）
  high_tight_flag.py    高而窄旗形（20 日大涨后窄幅整理）
  low_atr.py            低 ATR（波动率低 + 站上 MA20）
  turtle_trade.py       海龟突破（20 日新高）

■ 口径说明
  原版依赖 pandas K 线（含 p_chg/换手率）；本移植用 vipdoc 日线自算涨跌幅，
  换手率不可得，改用「放量 = 成交量 / 20 日均量」代理。

■ 用法
  python -X utf8 -m data.classic_scan --pattern parking_apron --limit 800 --json
  python -X utf8 -m data.classic_scan --all --limit 800 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PATTERNS = ["parking_apron", "breakthrough_platform", "backtrace_ma250",
            "high_tight_flag", "low_atr", "turtle"]


_BARS_CACHE: Dict[str, Any] = {}


def _bars(code: str, n: int = 300) -> Optional[Dict[str, np.ndarray]]:
    k = str(code)[-6:]
    if k in _BARS_CACHE:
        return _BARS_CACHE[k]
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v or len(v["close"]) < 60:
        return None
    k = min(n, len(v["close"]))
    d = {k2: v[k2][-k:] for k2 in ("open", "high", "low", "close") if k2 in v}
    if "volume" not in v:
        d["volume"] = np.ones(k)
    else:
        d["volume"] = v["volume"][-k:]
    d["dates"] = [int(x) for x in v["dates"][-k:]]
    d["pct"] = np.concatenate([[0.0], np.diff(d["close"]) / np.maximum(d["close"][:-1], 1e-9) * 100])
    _BARS_CACHE[k] = d
    return d


def _ma(a: np.ndarray, n: int) -> np.ndarray:
    if len(a) < n:
        return np.array([])
    return np.convolve(a, np.ones(n) / n, mode="valid")


def p_parking_apron(d: Dict[str, np.ndarray]) -> bool:
    """涨停后 3 日：站上涨停收盘价、实体 <3%、振幅 <5%、日涨跌 ±5% 内。"""
    c, o, h, l, pct = d["close"], d["open"], d["high"], d["low"], d["pct"]
    vol = d["volume"]
    v20 = float(np.mean(vol[-21:-1])) if len(vol) > 21 else float(np.mean(vol))
    for i in range(len(c) - 3, max(2, len(c) - 15), -1):
        if pct[i] > 9.5 and vol[i] > v20 * 1.2:   # 放量涨停
            lu_close = c[i]
            if len(c) - i - 1 < 3:
                continue
            d1 = i + 1
            if not (o[d1] > lu_close and c[d1] > lu_close and abs(c[d1] / o[d1] - 1) < 0.03):
                return False
            for j in (i + 2, i + 3):
                if j >= len(c):
                    return False
                if not (o[j] > lu_close and c[j] > o[j] and -5 < pct[j] < 5
                        and abs(c[j] / o[j] - 1) < 0.03 and (h[j] - l[j]) / o[j] < 0.05):
                    return False
            return True
    return False


def p_breakthrough_platform(d: Dict[str, np.ndarray]) -> bool:
    c, h, vol = d["close"], d["high"], d["volume"]
    n = 60
    if len(c) < n + 5:
        return False
    plat_hi = float(np.max(h[-n - 1:-1]))
    plat_range = float(np.max(h[-n:]) - np.min(d["low"][-n:])) / max(float(np.mean(c[-n:])), 1e-9)
    v20 = float(np.mean(vol[-21:-1])) if len(vol) > 21 else 1.0
    return bool(c[-1] > plat_hi and plat_range < 0.35 and vol[-1] > v20 * 1.3)


def p_backtrace_ma250(d: Dict[str, np.ndarray]) -> bool:
    c = d["close"]
    if len(c) < 270:
        return False
    ma250 = _ma(c, 250)
    if len(ma250) < 25:
        return False
    cur, cur20 = float(ma250[-1]), float(ma250[-21])
    return bool(ma250[-1] > ma250[-21] and -0.05 < c[-1] / cur - 1 < 0.03 and c[-1] > cur * 0.97)


def p_high_tight_flag(d: Dict[str, np.ndarray]) -> bool:
    c, h, l = d["close"], d["high"], d["low"]
    if len(c) < 40:
        return False
    gain20 = c[-21] / c[-41] - 1 if len(c) > 41 else 0
    if gain20 < 0.25:
        return False
    flag = slice(-5, None)
    amp = (float(np.max(h[flag]) - np.min(l[flag]))) / max(float(c[-1]), 1e-9)
    return bool(amp < 0.10 and c[-1] >= c[-6] * 0.95)


def p_low_atr(d: Dict[str, np.ndarray]) -> bool:
    c, h, l = d["close"], d["high"], d["low"]
    if len(c) < 20:
        return False
    tr = np.maximum(h[-14:] - l[-14:], np.maximum(np.abs(h[-14:] - c[-15:-1]), np.abs(l[-14:] - c[-15:-1])))
    atr = float(np.mean(tr)) / max(float(c[-1]), 1e-9)
    ma20 = float(np.mean(c[-20:]))
    return bool(atr < 0.035 and c[-1] > ma20)


def p_turtle(d: Dict[str, np.ndarray]) -> bool:
    c, h = d["close"], d["high"]
    if len(c) < 21:
        return False
    return bool(c[-1] > float(np.max(h[-21:-1])))


CHECK = {"parking_apron": p_parking_apron, "breakthrough_platform": p_breakthrough_platform,
         "backtrace_ma250": p_backtrace_ma250, "high_tight_flag": p_high_tight_flag,
         "low_atr": p_low_atr, "turtle": p_turtle}


def scan(pattern: str, codes: List[str]) -> Dict[str, Any]:
    fn = CHECK.get(pattern)
    if not fn:
        return {"ok": False, "error": f"未知形态 {pattern}，可选 {PATTERNS}"}
    hits = []
    for c in codes:
        d = _bars(c)
        if not d:
            continue
        try:
            if fn(d):
                hits.append({"code": str(c)[-6:], "close": round(float(d["close"][-1]), 2),
                             "pct": round(float(d["pct"][-1]), 2)})
        except Exception:
            continue
    return {"ok": True, "pattern": pattern, "scanned": len(codes), "hits": len(hits), "items": hits}


def scan_all_fast(codes: List[str], patterns: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """单次加载每只票，跑全部形态；返回 {pattern: [codes]}。"""
    pats = patterns or PATTERNS
    out: Dict[str, List[str]] = {p: [] for p in pats}
    for c in codes:
        d = _bars(c)
        if not d:
            continue
        for p in pats:
            try:
                if CHECK[p](d):
                    out[p].append(str(c)[-6:])
            except Exception:
                continue
    return out


def scan_all(codes: List[str]) -> Dict[str, Any]:
    out = {}
    for p in PATTERNS:
        r = scan(p, codes)
        out[p] = {"hits": r["hits"], "codes": [x["code"] for x in r["items"][:50]]}
    return {"ok": True, "patterns": out, "scanned": len(codes)}


def _codes(limit: int) -> List[str]:
    try:
        from data import strategies as S
        return [str(r.get("code"))[-6:] for r in S.snapshot()][:limit]
    except Exception:
        return []


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="经典形态扫描（myhhub/stock 移植）")
    ap.add_argument("--pattern", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--limit", type=int, default=800)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    codes = _codes(a.limit)
    if a.all:
        out = scan_all(codes)
    elif a.pattern:
        out = scan(a.pattern, codes)
    else:
        out = {"ok": True, "patterns": PATTERNS}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

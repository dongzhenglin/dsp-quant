# -*- coding: utf-8 -*-
r"""data/qstock_factors.py — qstock 有价值功能的移植（R789）

■ 移植来源
  https://github.com/tkfy920/qstock
  - `stock/stock_pool.py`：RPS（相对价格强度，欧奈尔）、财务指标打分模型（9 项）
  说明：qstock 大量函数是知识星球付费受限的 stub（MM趋势/资金流等直接 pass），
  真正可复刻的是 **RPS 算法** 与 **财务打分模型**，本模块按公开算法独立实现。

■ RPS（Relative Price Strength）
  对每个窗口 w∈{5,20,60,120,250}：ret_w = close/close[-w]-1，
  截面百分位 = (1 - rank/n)*100，再取多窗口平均得 RPS 综合。
  欧奈尔常用：RPS120 > 80 视为强势股。

■ 财务打分（0~100，可解释）
  | 项 | 权重 | 说明 |
  | 营收增速 | 20 | >30% 满分，线性 |
  | 净利增速(EPS同比) | 20 | >30% 满分 |
  | ROE | 15 | >15% 满分 |
  | 毛利率 | 10 | >40% 满分 |
  | 负债率(越低越好) | 10 | <30% 满分 |
  | PE(越低越好) | 15 | <15 满分，>60 归零 |
  | PB(越低越好) | 5 | <1.5 满分 |
  | PEG | 5 | 0.1~1.0 满分 |
  经营现金流/费用率/周转：gpcw 无对应字段 → **不参与打分**（如实注明）

■ 用法
  python -X utf8 -m data.qstock_factors --json rps --limit 500
  python -X utf8 -m data.qstock_factors --json fin --limit 300
  python -X utf8 -m data.qstock_factors --json ic
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

RPS_WINDOWS = (5, 20, 60, 120, 250)


def _bars(code: str) -> Optional[Dict[str, np.ndarray]]:
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v or len(v["close"]) < 260:
        return None
    return {"dates": [int(x) for x in v["dates"]], "close": v["close"]}


def _codes(limit: int) -> List[str]:
    try:
        from data import strategies as S
        return [str(r.get("code"))[-6:] for r in S.snapshot()][:limit]
    except Exception:
        return []


def _rank_pct(x: np.ndarray) -> np.ndarray:
    order = np.argsort(np.argsort(x))
    n = len(x)
    return (1 - order / max(1, n - 1)) * 100


def rps(codes: Optional[List[str]] = None, limit: int = 500) -> Dict[str, Any]:
    """当前截面 RPS：多窗口收益 → 截面百分位 → 综合。"""
    cs = codes or _codes(limit)
    rows = []
    for c in cs:
        b = _bars(c)
        if not b:
            continue
        cl = b["close"]
        r = {}
        ok = True
        for w in RPS_WINDOWS:
            if len(cl) <= w:
                ok = False
                break
            r[w] = cl[-1] / cl[-1 - w] - 1
        if not ok:
            continue
        rows.append({"code": c, "rets": r})
    if len(rows) < 30:
        return {"ok": False, "error": "样本不足"}
    out = []
    for w in RPS_WINDOWS:
        vals = np.array([x["rets"][w] for x in rows])
        pct = _rank_pct(vals)
        for i, x in enumerate(rows):
            x.setdefault("rps", {})[w] = round(float(pct[i]), 1)
    for x in rows:
        x["rpsScore"] = round(float(np.mean([x["rps"][w] for w in RPS_WINDOWS])), 1)
    rows.sort(key=lambda x: -x["rpsScore"])
    out = [{"code": x["code"], "rpsScore": x["rpsScore"],
            **{f"rps{w}": x["rps"][w] for w in RPS_WINDOWS}} for x in rows]
    return {"ok": True, "n": len(out), "top": out[:50], "note": "RPS 综合=五窗口截面百分位均值；>80 为强势"}


def rps_ic(limit: int = 400, step: int = 5, horizon: int = 5) -> Dict[str, Any]:
    """RPS 的历史 Rank IC（按 HS300 日历对齐）。"""
    from data import sf_backtest as SF
    idx = SF.load_day("000300")
    if not idx:
        return {"ok": False, "error": "无 HS300 日历"}
    cal = [int(x) for x in idx["dates"]]
    codes = _codes(limit)
    data = {}
    for c in codes:
        v = SF.load_day(c)
        if v and len(v["close"]) > 300:
            data[c] = v
    if len(data) < 50:
        return {"ok": False, "error": "样本不足"}
    di = {c: {int(d): i for i, d in enumerate(data[c]["dates"])} for c in data}
    out: Dict[str, List[float]] = {}
    for w in RPS_WINDOWS:
        out[f"rps{w}"] = []
    use = cal[-400:][::step]
    for d in use:
        rets = {}
        fwds = {}
        for c, v in data.items():
            i = di[c].get(d)
            if i is None or i < max(RPS_WINDOWS) or i + horizon >= len(v["close"]):
                continue
            cl = v["close"]
            rets[c] = {w: cl[i] / cl[i - w] - 1 for w in RPS_WINDOWS}
            fwds[c] = cl[i + horizon] / cl[i] - 1
        common = [c for c in rets if c in fwds]
        if len(common) < 40:
            continue
        y = np.array([fwds[c] for c in common])
        for w in RPS_WINDOWS:
            x = np.array([rets[c][w] for c in common])
            rx, ry = _rank_pct(x), _rank_pct(y)
            if rx.std() > 0 and ry.std() > 0:
                out[f"rps{w}"].append(float(np.corrcoef(rx, ry)[0, 1]))
    res = {}
    for k, v in out.items():
        if not v:
            res[k] = None
            continue
        a = np.asarray(v)
        res[k] = {"ic": round(float(a.mean()), 4), "icStd": round(float(a.std()), 4),
                  "icir": round(float(a.mean() / a.std()), 3) if a.std() > 0 else None,
                  "t": round(float(a.mean() / (a.std() / math.sqrt(len(a)))), 2) if a.std() > 0 else None,
                  "periods": len(a)}
    return {"ok": True, "codes": len(data), "horizon": horizon, "factors": res,
            "window": f"{use[0]}-{use[-1]}"}


def _fin() -> Dict[str, Dict[str, Any]]:
    from data import strategies as S
    try:
        return S._fin_annual()
    except Exception:
        return {}


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def fin_score(code: str, pe: Optional[float], pb: Optional[float]) -> Dict[str, Any]:
    """9 项财务打分（0~100，可解释）。"""
    q = _fin().get(str(code)[-6:]) or {}
    roe, growth, revg, gm, debt = q.get("roe"), q.get("growth"), q.get("revGrowth"), q.get("gm"), q.get("debt")
    parts = {}
    parts["营收增速"] = 20 * _clip((revg or 0) / 0.30, 0, 1)
    parts["净利增速"] = 20 * _clip((growth or 0) / 0.30, 0, 1)
    parts["ROE"] = 15 * _clip((roe or 0) / 15.0, 0, 1)
    parts["毛利率"] = 10 * _clip((gm or 0) / 40.0, 0, 1)
    parts["负债率"] = 10 * (1 - _clip(((debt or 50) - 30) / 50, 0, 1))
    pe_v = pe if (isinstance(pe, (int, float)) and pe > 0) else 999
    parts["PE"] = 15 * _clip((60 - pe_v) / 45, 0, 1)
    pb_v = pb if (isinstance(pb, (int, float)) and pb > 0) else 99
    parts["PB"] = 5 * _clip((6 - pb_v) / 4.5, 0, 1)
    peg = (pe_v / (growth * 100)) if (growth and growth > 0 and pe_v > 0) else None
    parts["PEG"] = 5 * (1 - _clip(abs((peg or 2) - 0.55) / 1.0, 0, 1))
    total = round(sum(parts.values()), 1)
    return {"code": str(code)[-6:], "score": total,
            "parts": {k: round(v, 1) for k, v in parts.items()},
            "roe": roe, "growth": round(growth * 100, 1) if growth is not None else None,
            "revGrowth": round(revg * 100, 1) if revg is not None else None,
            "gm": round(gm, 1) if gm is not None else None, "debt": round(debt, 1) if debt is not None else None,
            "pe": pe, "pb": pb}


def fin_rank(limit: int = 300, top: int = 50) -> Dict[str, Any]:
    try:
        from data import strategies as S
        fac = S.factors()
    except Exception:
        return {"ok": False, "error": "无行情因子"}
    rows = []
    for c, f in list(fac.items())[:limit]:
        if not f.get("tradable"):
            continue
        r = fin_score(c, f.get("pe"), f.get("pb"))
        r["name"] = f.get("name")
        rows.append(r)
    rows.sort(key=lambda r: -r["score"])
    return {"ok": True, "n": len(rows), "top": rows[:top],
            "note": "财务打分 0~100；经营现金流/费用率/周转字段缺失未计分"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="qstock 因子移植（RPS / 财务打分）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rps")
    r.add_argument("--limit", type=int, default=500)
    ic = sub.add_parser("ic")
    ic.add_argument("--limit", type=int, default=400)
    ic.add_argument("--horizon", type=int, default=5)
    f = sub.add_parser("fin")
    f.add_argument("--limit", type=int, default=300)
    f.add_argument("--top", type=int, default=50)
    a = ap.parse_args(argv)
    if a.cmd == "rps":
        out = rps(limit=a.limit)
    elif a.cmd == "ic":
        out = rps_ic(a.limit, horizon=a.horizon)
    else:
        out = fin_rank(a.limit, a.top)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

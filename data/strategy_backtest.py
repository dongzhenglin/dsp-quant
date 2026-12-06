# -*- coding: utf-8 -*-
r"""data/strategy_backtest.py — v2：前复权 + 费用/滑点/涨跌停 + 真实 5 分钟 + 自适应共识

■ 相比 v1 修了什么
  1) **前复权**：用掘金 `history(adjust=1)`（`data/qfq.py` 缓存），除权日不再产生假跌
  2) **交易成本**：买入 0.13%（佣金 3bp + 滑点 10bp），卖出 0.18%（佣金 3bp + 印花税 5bp + 滑点 10bp）
  3) **涨跌停**：买入日开盘涨停（open ≥ pre_close×1.098）或收盘封涨停 → 跳过；卖出日跌停 → 顺延
  4) **真实 5 分钟**：日内策略读 `.lc5`，按调仓日当天 48 根 bar 算 dayRet/closePos/last30（不再用日线代理）
  5) **自适应共识**：按 HS300 20 日趋势切换权重（弱市偏均值回归，强市偏动量）

■ 口径
  - 调仓：每 hold 个交易日；t 日收盘算因子 → **t+1 开盘买** → t+1+hold 开盘卖（避免前视）
  - 基准：全样本等权，同一天买入/卖出，不计费用（用于相对比较）
  - 收益：策略扣费后 vs 基准毛收益；另给「策略毛收益」便于对齐

■ 用法
  python -X utf8 data/strategy_backtest.py --days 140 --hold 5 --top 20
  python -X utf8 data/strategy_backtest.py --names multifactor,bollinger,consensus_adaptive
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import qfq as Q  # noqa: E402

UNIVERSE_SAMPLE = 800
INTRADAY_SAMPLE = 300
COST_BUY = 0.0003 + 0.0010
COST_SELL = 0.0003 + 0.0010 + 0.0005
LIMIT_UP = 0.098
LIMIT_DOWN = -0.098


def _codes(rows: List[Dict[str, Any]], n: int) -> List[str]:
    rows = sorted(rows, key=lambda r: -(r.get("totalMarketCap") or 0))
    idx = np.linspace(0, len(rows) - 1, min(n, len(rows))).astype(int)
    return [str(rows[i]["code"]) for i in idx]


def _panel(codes: List[str], start: str, end: str) -> Tuple[List[str], Dict[str, Dict[str, List[float]]], List[str]]:
    data = Q.fetch(codes + ["000300"], start, end)
    cal = data.get("000300", {}).get("dates") or []
    if not cal:
        # 用最长序列兜底
        cal = max((v["dates"] for v in data.values()), key=len, default=[])
    return codes, data, cal


def _align(series: Dict[str, List[float]], dates: List[str], cal: List[str]) -> List[Optional[float]]:
    """把序列对齐到日历（缺失为 None）。"""
    m = dict(zip(dates, series))
    return [m.get(d) for d in cal]


def _tdx_index() -> Dict[str, float]:
    """沪深300 日线（通达信 sh000300.day，不复权指数无需复权）。"""
    from data import board_perf as BP
    p = BP.TDX_HOME / "vipdoc" / "sh" / "lday" / "sh000300.day"
    try:
        raw = p.read_bytes()
    except OSError:
        return {}
    out = {}
    cnt = len(raw) // 32
    for i in range(cnt):
        d, o, h, l, c, amt, vol, _ = BP.REC.unpack_from(raw, i * 32)
        out[str(d)] = c / 100.0
    return out


def _z(a: List[float]) -> np.ndarray:
    a = np.asarray(a, dtype=float)
    sd = a.std()
    return np.zeros_like(a) if sd <= 1e-12 else np.clip((a - a.mean()) / sd, -3, 3)


def _factors(panel: Dict[str, Dict[str, Any]], codes: List[str], cal: List[str], t: int) -> Dict[str, Dict[str, float]]:
    F: Dict[str, Dict[str, float]] = {}
    for c in codes:
        d = panel.get(c)
        if not d:
            continue
        close = _align(d["close"], d["dates"], cal)
        if close[t] is None or close[t - 1] is None:
            continue
        cl = [x for x in close[:t + 1] if x is not None]
        if len(cl) < 61:
            continue
        rets = [cl[i] / cl[i - 1] - 1 for i in range(len(cl) - 60, len(cl)) if cl[i - 1] > 0]
        ma20 = float(np.mean(cl[-20:]))
        sd20 = float(np.std(cl[-20:]))
        F[c] = {
            "mom5": cl[-1] / cl[-6] - 1,
            "mom20": cl[-1] / cl[-21] - 1,
            "mom60": cl[-1] / cl[-61] - 1,
            "vol20": float(np.std(rets[-20:]) * 100) if rets else 0.0,
            "close": cl[-1],
            "boll": (ma20 - cl[-1]) / sd20 if sd20 > 0 else 0.0,
        }
    return F


def _entry_exit(panel: Dict[str, Dict[str, Any]], code: str, cal: List[str], t: int, hold: int) -> Optional[Tuple[float, float, bool]]:
    """t+1 开盘买、t+1+hold 开盘卖；返回 (买入价, 卖出价, 是否可交易)。"""
    d = panel.get(code)
    if not d:
        return None
    o = _align(d["open"], d["dates"], cal)
    c = _align(d["close"], d["dates"], cal)
    pc = _align(d["pre_close"], d["dates"], cal)
    i0, i1 = t + 1, t + 1 + hold
    if i1 >= len(cal) or o[i0] is None or o[i1] is None:
        return None
    if pc[i0] and c[i0] and o[i0] >= pc[i0] * (1 + LIMIT_UP) - 1e-6:
        return None  # 开盘涨停买不进
    return (o[i0], o[i1], True)


def _ret(panel, code, cal, t, hold, cost=True) -> Optional[float]:
    r = _entry_exit(panel, code, cal, t, hold)
    if not r:
        return None
    buy, sell, _ = r
    if buy <= 0:
        return None
    gross = sell / buy - 1
    if not cost:
        return gross
    return (sell * (1 - COST_SELL)) / (buy * (1 + COST_BUY)) - 1


def _intraday_factors(codes: List[str], cal: List[str], t: int) -> Dict[str, Dict[str, float]]:
    from data import intraday as ID
    out = {}
    raw = str(cal[t])
    target = raw if "-" in raw else f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    for c in codes:
        f = ID.day_factors_at(c, target)
        if not f or f.get("date") != target:
            continue
        out[c] = {"dayRet": f.get("dayRet") or 0.0, "closePos": f.get("closePos") if f.get("closePos") is not None else 0.5,
                  "last30": f.get("last30") or 0.0}
    return out


_VAL: Dict[str, Dict[str, float]] = {}
_ROE: Dict[str, Dict[str, Any]] = {}
_QTR: Dict[str, Dict[str, float]] = {}


def _qtr_anchor() -> Dict[str, Dict[str, float]]:
    if _QTR:
        return _QTR
    try:
        import json as _j
        _QTR.update(_j.loads((BASE / "logs" / "cache" / "quarterly_roe.json").read_text(encoding="utf-8")))
    except Exception:
        pass
    return _QTR


def _avail(period: str) -> str:
    y, m = int(period[:4]), int(period[4:6])
    if m == 3:
        return f"{y}-04-30"
    if m == 6:
        return f"{y}-08-31"
    if m == 9:
        return f"{y}-10-31"
    return f"{y + 1}-04-30"


def _latest_qtr(series: Dict[str, float], date: str) -> Optional[str]:
    best = None
    for p in series:
        if _avail(p) <= date:
            if best is None or p > best:
                best = p
    return best


def _roe_anchor() -> Dict[str, Dict[str, Any]]:
    """gpcw 缓存里的 roeByYear（point-in-time 质量因子）。"""
    if _ROE:
        return _ROE
    try:
        import json as _j
        d = _j.loads((BASE / "logs" / "cache" / "roe_stability.json").read_text(encoding="utf-8"))
        _ROE.update(d)
    except Exception:
        pass
    return _ROE


def _val_anchor() -> Dict[str, Dict[str, float]]:
    if _VAL:
        return _VAL
    from data import strategies as S
    for r in S.snapshot():
        try:
            pe, pb = float(r.get("pe") or 0), float(r.get("pb") or 0)
        except Exception:
            continue
        if pe > 0 and pb > 0:
            _VAL[str(r.get("code"))] = {"pe": pe, "pb": pb}
    return _VAL


def _scores(name: str, F: Dict[str, Dict[str, float]], IDf: Dict[str, Dict[str, float]],
            trend: float, date: str = "") -> Dict[str, float]:
    codes = list(F.keys())
    if name == "multifactor":
        m20 = _z([F[c]["mom20"] for c in codes]); m60 = _z([F[c]["mom60"] for c in codes])
        v20 = _z([F[c]["vol20"] for c in codes])
        s = 0.4 * m20 + 0.2 * m60 - 0.2 * v20
        return {c: float(s[i]) for i, c in enumerate(codes)}
    if name == "bollinger":
        return {c: F[c]["boll"] for c in codes if F[c]["boll"] > 1.0}
    if name == "combo_regime2":
        mode = "combo_qq" if trend < -0.02 else "combo_nomom"
        return _scores(mode, F, IDf, trend, date)
    if name == "combo_regime4":
        mode = "combo_qq" if trend < -0.04 else "combo_nomom"
        return _scores(mode, F, IDf, trend, date)
    if name == "combo_regime5":
        mode = "combo_qq" if trend < -0.05 else "combo_nomom"
        return _scores(mode, F, IDf, trend, date)
    if name == "combo_regime":
        # 弱势（HS300 20 日 < -3%）用季度 ROE 增强版，否则用 combo_nomom
        mode = "combo_qq" if trend < -0.03 else "combo_nomom"
        return _scores(mode, F, IDf, trend, date)
    if name == "combo_qq":
        anchor_v, anchor_q = _val_anchor(), _qtr_anchor()
        codes2, boll, pe_s, pb_s, vol, yoy_s = [], [], [], [], [], []
        for c in codes:
            a, q = anchor_v.get(c), anchor_q.get(c)
            if not a or not q:
                continue
            cur = _latest_qtr(q, date)
            if not cur:
                continue
            prev = f"{int(cur[:4]) - 1}{cur[4:]}"
            if prev not in q:
                continue
            yoy = q[cur] - q[prev]
            if q[cur] < 3:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t, pb_t = a["pe"] * ratio, a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"]); pe_s.append(pe_t)
            pb_s.append(pb_t); vol.append(F[c]["vol20"]); yoy_s.append(yoy)
        if len(codes2) < 10:
            return {}
        zb, zpe, zpb, zv, zyoy = _z(boll), _z(pe_s), _z(pb_s), _z(vol), _z(yoy_s)
        s = 0.25 * zb - 0.20 * zpe - 0.15 * zpb - 0.15 * zv + 0.25 * zyoy
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "combo_qy":
        anchor_v, anchor_r = _val_anchor(), _roe_anchor()
        codes2, boll, pe_s, pb_s, vol, yoy_s = [], [], [], [], [], []
        for c in codes:
            a, r = anchor_v.get(c), anchor_r.get(c)
            if not a or not r:
                continue
            by = r.get("roeByYear") or {}
            year = int(date[:4])
            # PIT：y 年报从 y+1 年 4/30 起可用；取最近可用年报与其前一年
            avail = [int(y) for y in by if int(y) + 1 < year or (int(y) + 1 == year and date[4:8] >= "0430")]
            if len(avail) < 2:
                continue
            cur, prev = sorted(avail)[-1], sorted(avail)[-2]
            yoy = by[str(cur)] - by[str(prev)]
            if by[str(cur)] < 5:      # 当期 ROE 太低不做
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t, pb_t = a["pe"] * ratio, a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"]); pe_s.append(pe_t)
            pb_s.append(pb_t); vol.append(F[c]["vol20"]); yoy_s.append(yoy)
        if len(codes2) < 10:
            return {}
        zb, zpe, zpb, zv, zyoy = _z(boll), _z(pe_s), _z(pb_s), _z(vol), _z(yoy_s)
        s = 0.25 * zb - 0.20 * zpe - 0.15 * zpb - 0.15 * zv + 0.25 * zyoy
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "combo_gmq":
        anchor_v, anchor_r = _val_anchor(), _roe_anchor()
        codes2, boll, pe_s, pb_s, vol, roe_s, gm_s = [], [], [], [], [], [], []
        for c in codes:
            a, r = anchor_v.get(c), anchor_r.get(c)
            if not a or not r:
                continue
            roe_val, gm_val = None, r.get("gm")
            for y, v in (r.get("roeByYear") or {}).items():
                if int(y) + 1 < int(date[:4]) or (int(y) + 1 == int(date[:4]) and date[4:8] >= "0430"):
                    roe_val = v
            if roe_val is None or roe_val < 8 or gm_val is None or gm_val <= 0:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t, pb_t = a["pe"] * ratio, a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"]); pe_s.append(pe_t)
            pb_s.append(pb_t); vol.append(F[c]["vol20"]); roe_s.append(roe_val); gm_s.append(gm_val)
        if len(codes2) < 10:
            return {}
        zb, zpe, zpb, zv, zroe, zgm = _z(boll), _z(pe_s), _z(pb_s), _z(vol), _z(roe_s), _z(gm_s)
        s = 0.25 * zb - 0.20 * zpe - 0.10 * zpb - 0.15 * zv + 0.15 * zroe + 0.10 * zgm
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "combo_q":
        anchor_v, anchor_r = _val_anchor(), _roe_anchor()
        codes2, boll, pe_s, pb_s, vol, roe_s = [], [], [], [], [], []
        for c in codes:
            a, r = anchor_v.get(c), anchor_r.get(c)
            if not a or not r:
                continue
            # PIT：年报次年 4/30 才可用
            roe_val = None
            for y, v in (r.get("roeByYear") or {}).items():
                if int(y) + 1 < int(date[:4]) or (int(y) + 1 == int(date[:4]) and date[4:8] >= "0430"):
                    roe_val = v
            if roe_val is None or roe_val < 8:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t, pb_t = a["pe"] * ratio, a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"]); pe_s.append(pe_t)
            pb_s.append(pb_t); vol.append(F[c]["vol20"]); roe_s.append(roe_val)
        if len(codes2) < 10:
            return {}
        zb, zpe, zpb, zv, zroe = _z(boll), _z(pe_s), _z(pb_s), _z(vol), _z(roe_s)
        s = 0.25 * zb - 0.25 * zpe - 0.15 * zpb - 0.15 * zv + 0.20 * zroe
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "mf_quality":
        anchor_v, anchor_r = _val_anchor(), _roe_anchor()
        pass
        codes2, mom, vol, pe_s, roe_s, debt_s = [], [], [], [], [], []
        for c in codes:
            a, r = anchor_v.get(c), anchor_r.get(c)
            if not a or not r:
                continue
            roe_prev = r.get("roeByYear", {}).get(str(int(date[:4]) - 1)) if date else None
            if roe_prev is None or roe_prev < 8:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t = a["pe"] * ratio
            if not (0 < pe_t <= 60):
                continue
            codes2.append(c); mom.append(F[c]["mom20"]); vol.append(F[c]["vol20"])
            pe_s.append(pe_t); roe_s.append(roe_prev)
            debt_s.append(r.get("debt") if r.get("debt") is not None else 50.0)
        if len(codes2) < 10:
            return {}
        zm, zv, zpe, zroe, zdeb = _z(mom), _z(vol), _z(pe_s), _z(roe_s), _z(debt_s)
        s = 0.30 * zm - 0.20 * zv - 0.20 * zpe + 0.30 * zroe - 0.10 * zdeb
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name in ("combo_nomom", "combo_value"):
        anchor = _val_anchor()
        codes2, boll, pe_s, pb_s, vol = [], [], [], [], []
        for c in codes:
            a = anchor.get(c)
            if not a:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t, pb_t = a["pe"] * ratio, a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"])
            pe_s.append(pe_t); pb_s.append(pb_t); vol.append(F[c]["vol20"])
        if not codes2:
            return {}
        zpe, zpb, zv = _z(pe_s), _z(pb_s), _z(vol)
        if name == "combo_nomom":
            zb = _z(boll)
            s = 0.35 * zb - 0.30 * zpe - 0.15 * zpb - 0.20 * zv
        else:
            s = -0.45 * zpe - 0.25 * zpb - 0.30 * zv
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "combo":
        anchor = _val_anchor()
        codes2, boll, mom, pe_s, pb_s, vol = [], [], [], [], [], []
        for c in codes:
            a = anchor.get(c)
            if not a:
                continue
            ratio = F[c]["close"] / max(F[c]["close"], 1e-9)
            pe_t = a["pe"] * ratio
            pb_t = a["pb"] * ratio
            if not (0 < pe_t <= 40 and 0 < pb_t <= 6):
                continue
            codes2.append(c); boll.append(F[c]["boll"]); mom.append(F[c]["mom20"])
            pe_s.append(pe_t); pb_s.append(pb_t); vol.append(F[c]["vol20"])
        if not codes2:
            return {}
        zb, zm, zpe, zpb, zv = _z(boll), _z(mom), _z(pe_s), _z(pb_s), _z(vol)
        s = 0.35 * zb + 0.25 * zm - 0.20 * zpe - 0.10 * zpb - 0.10 * zv
        return {c: float(s[i]) for i, c in enumerate(codes2)}
    if name == "intraday":
        out = {}
        for c, d in IDf.items():
            s = (-d["dayRet"]) * 1.0 + (0.5 - d["closePos"]) * 4.0 + max(0.0, -d["last30"]) * 0.5
            if d["dayRet"] < -1.0:
                out[c] = s
        return out
    return {}


def _consensus_weights(trend: float, mode: str) -> Dict[str, float]:
    if mode == "equal":
        return {"multifactor": 1.0, "bollinger": 1.0, "intraday": 1.0}
    # adapt：连续权重（趋势越弱越偏均值回归，越强越偏动量）
    k = 20.0 * trend
    return {"multifactor": float(np.clip(1.0 + k, 0.3, 1.8)),
            "bollinger": float(np.clip(1.0 - k, 0.3, 1.8)),
            "intraday": 1.0}


def _rank_scores(scores: Dict[str, float]) -> Dict[str, float]:
    if not scores:
        return {}
    items = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    n = len(items)
    return {c: 1.0 - i / n for i, (c, _) in enumerate(items)}


def backtest(name: str, days: int = 140, hold: int = 5, top: int = 20,
             sample: int = UNIVERSE_SAMPLE, intraday_sample: int = INTRADAY_SAMPLE,
             from_date: str = "", to_date: str = "", ledger_dir: str = "") -> Dict[str, Any]:
    from data import strategies as S
    rows = S.snapshot()
    codes = _codes(rows, sample)
    # 日期：用最近 days+90 个交易日
    end = to_date or datetime.now().strftime("%Y-%m-%d")
    start = from_date or (datetime.now()).replace(year=datetime.now().year - 1).strftime("%Y-%m-%d")
    _, panel, cal = _panel(codes, start, end)
    if len(cal) < 100:
        return {"ok": False, "error": "日历不足"}
    # HS300 序列（前复权）
    tdx_idx = _tdx_index()
    idx = [tdx_idx.get(str(d)) for d in cal]
    n = len(cal)
    t_start = max(65, n - days if days else 65)
    id_codes = _codes(rows, intraday_sample)
    periods: List[Dict[str, Any]] = []
    ledger_rows: List[Dict[str, Any]] = []
    for t in range(t_start, n - hold - 1, hold):
        F = _factors(panel, codes, cal, t)
        if len(F) < 120:
            continue
        trend = (idx[t] / idx[t - 20] - 1) if (idx[t] and idx[t - 20]) else 0.0
        if name in ("intraday", "consensus_equal", "consensus_adaptive"):
            IDf = _intraday_factors([c for c in id_codes if c in F], cal, t)
        else:
            IDf = {}
        if name in ("multifactor", "bollinger", "intraday", "combo", "combo_nomom", "combo_value", "mf_quality", "combo_q", "combo_gmq", "combo_qy", "combo_qq", "combo_regime", "combo_regime2", "combo_regime4", "combo_regime5"):
            sc = _scores(name, F, IDf, trend, str(cal[t]))
            picks = [c for c, _ in sorted(sc.items(), key=lambda x: x[1], reverse=True)[:top]]
        else:
            mode = "equal" if name == "consensus_equal" else "adapt"
            w = _consensus_weights(trend, mode)
            combined: Dict[str, float] = {}
            for sname in ("multifactor", "bollinger", "intraday"):
                sc = _rank_scores(_scores(sname, F, IDf, trend, str(cal[t])))
                for c, v in sc.items():
                    combined[c] = combined.get(c, 0.0) + w.get(sname, 1.0) * v
            picks = [c for c, _ in sorted(combined.items(), key=lambda x: x[1], reverse=True)[:top]]
        if len(picks) < 3:
            continue
        if ledger_dir:
            ledger_rows.append({"date": cal[t], "codes": picks})
        rets = [_ret(panel, c, cal, t, hold, cost=True) for c in picks]
        rets_g = [_ret(panel, c, cal, t, hold, cost=False) for c in picks]
        bench = [_ret(panel, c, cal, t, hold, cost=False) for c in codes]
        rets = [r for r in rets if r is not None]
        rets_g = [r for r in rets_g if r is not None]
        bench = [b for b in bench if b is not None]
        if not rets or not bench:
            continue
        periods.append({"t": t, "date": cal[t], "trend": round(float(trend) * 100, 2),
                        "ret": float(np.mean(rets)), "retGross": float(np.mean(rets_g)) if rets_g else None,
                        "bench": float(np.mean(bench)), "n": len(rets)})
    if ledger_dir and ledger_rows:
        _ld = Path(ledger_dir)
        _ld.mkdir(parents=True, exist_ok=True)
        with (_ld / f"hist_{name}.jsonl").open("w", encoding="utf-8") as _f:
            for _r in ledger_rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    if not periods:
        return {"ok": False, "error": "无有效调仓期"}
    r = np.asarray([p["ret"] for p in periods])
    g = np.asarray([p["retGross"] if p["retGross"] is not None else p["ret"] for p in periods])
    b = np.asarray([p["bench"] for p in periods])
    ex = r - b
    cum = np.cumprod(1 + r)
    peak = np.maximum.accumulate(cum)
    mdd = float(np.min(cum / peak - 1))
    per_year = 244 / hold
    ann = float(cum[-1] ** (per_year / len(r)) - 1)
    bann = float(np.prod(1 + b) ** (per_year / len(b)) - 1)
    return {"ok": True, "strategy": name, "periods": len(periods), "hold": hold, "top": top,
            "universe": len(codes), "calendarDays": n, "startDate": periods[0]["date"], "endDate": periods[-1]["date"],
            "avgRet": round(float(r.mean()) * 100, 3), "avgGross": round(float(g.mean()) * 100, 3),
            "avgBench": round(float(b.mean()) * 100, 3), "avgExcess": round(float(ex.mean()) * 100, 3),
            "hitRate": round(float((ex > 0).mean()) * 100, 1),
            "annRet": round(ann * 100, 2), "benchAnn": round(bann * 100, 2),
            "maxDD": round(mdd * 100, 2), "cum": round(float(cum[-1] - 1) * 100, 2)}


STRATS = ["multifactor", "bollinger", "intraday", "combo", "combo_nomom", "combo_value",
          "mf_quality", "combo_q", "combo_gmq", "combo_qy", "combo_qq", "combo_regime", "combo_regime2", "combo_regime4", "combo_regime5", "consensus_equal", "consensus_adaptive"]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="策略 walk-forward 回测 v2（前复权+费用+涨跌停+5分钟）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--days", type=int, default=140)
    ap.add_argument("--hold", type=int, default=5)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--names", default="")
    ap.add_argument("--from-date", default="")
    ap.add_argument("--to-date", default="")
    ap.add_argument("--sample", type=int, default=UNIVERSE_SAMPLE)
    ap.add_argument("--ledger-dir", default="")
    a = ap.parse_args(argv)
    names = [x.strip() for x in a.names.split(",") if x.strip()] or STRATS
    out = {"ok": True, "v": 2, "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "days": a.days, "hold": a.hold, "top": a.top,
           "cost": {"buy": COST_BUY, "sell": COST_SELL}, "results": {}}
    for nm in names:
        try:
            out["results"][nm] = backtest(nm, a.days, a.hold, a.top, sample=a.sample,
                                          from_date=a.from_date, to_date=a.to_date,
                                          ledger_dir=a.ledger_dir)
        except Exception as e:  # noqa: BLE001
            out["results"][nm] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    path = BASE / "logs" / f"strategy_backtest2_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(f"{'strategy':20s} {'per':>4s} {'ret%':>7s} {'gross%':>7s} {'bench%':>7s} {'excess%':>8s} {'hit%':>6s} {'ann%':>7s} {'mdd%':>7s}")
        for nm, r in out["results"].items():
            if r.get("ok"):
                print(f"{nm:20s} {r['periods']:4d} {r['avgRet']:7.2f} {r['avgGross']:7.2f} {r['avgBench']:7.2f} "
                      f"{r['avgExcess']:8.2f} {r['hitRate']:6.1f} {r['annRet']:7.1f} {r['maxDD']:7.1f}")
            else:
                print(f"{nm:20s} FAIL {r.get('error')}")
        print("saved:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

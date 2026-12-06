# -*- coding: utf-8 -*-
r"""data/tsp_engine.py — TSP（tick-stock-panel）量化工作台引擎的轻量移植（R790）

■ 移植来源
  https://github.com/shy3130/tick-stock-panel
  - `backend/app/strategy/seeds/*.py`：策略模板（META + compute_signals 矩阵化信号）
  - `backend/app/backtest/matrix.py`：EMA/SHIFT/特征矩阵思路
  - `backend/app/strategy/monitor_rules.py`：监控规则（见 data/monitor_rules.py）
  - `backend/app/strategy/prompts/*`：LLM 策略定制流程（见 tools/strategy_builder.py）

■ 本移植的取舍
  原版是 FastAPI + DuckDB + React 的完整工作台；本模块只搬**矩阵信号引擎 + 策略模板**，
  用 numpy 在本地日线上计算，不引入服务端依赖。

■ 引擎能力
  - 特征矩阵：close/open/high/low/volume、pct、ma(n)、ema(n)、macd、rsi、vol_ratio、new_high、limit_up、ma_alignment
  - 策略模板：8 个（MACD金叉、均线金叉、多头排列、60日新高突破、回踩MA20、超跌反转、平台突破、涨停动量）
  - 回测：信号日等权买入，持有到出场或 max_hold，扣费，输出胜率/收益/回撤/超额
  - 扫描：当前交易日命中列表

■ 用法
  python -X utf8 -m data.tsp_engine --list --json
  python -X utf8 -m data.tsp_engine --backtest macd_golden --codes 300 --json
  python -X utf8 -m data.tsp_engine --scan bull_alignment --limit 800 --json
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

COST_BUY, COST_SELL = 0.0013, 0.0018


# ── 特征矩阵 ────────────────────────────────────────────────────────────────
def _load(code: str, n: int = 400) -> Optional[Dict[str, np.ndarray]]:
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v or len(v["close"]) < 80:
        return None
    k = min(n, len(v["close"]))
    o = {k2: v[k2][-k:].astype(float) for k2 in ("open", "high", "low", "close")}
    o["volume"] = v["volume"][-k:].astype(float) if "volume" in v else np.ones(k)
    o["dates"] = [int(x) for x in v["dates"][-k:]]
    with np.errstate(divide="ignore", invalid="ignore"):
        o["pct"] = np.concatenate([[0.0], np.diff(o["close"]) / np.where(o["close"][:-1] > 0, o["close"][:-1], np.nan) * 100])
    return o


def _ma(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    if len(a) >= n:
        csum = np.cumsum(np.nan_to_num(a))
        out[n - 1:] = (csum[n - 1:] - np.concatenate([[0], csum[:-n]])) / n
    return out


def _ema(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    alpha = 2 / (n + 1)
    prev = np.nan
    for i in range(len(a)):
        if not np.isfinite(a[i]):
            out[i] = prev
            continue
        prev = a[i] if not np.isfinite(prev) else alpha * a[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def features(b: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    c, h, l, v = b["close"], b["high"], b["low"], b["volume"]
    f: Dict[str, np.ndarray] = {}
    for n in (5, 10, 20, 60, 120):
        f[f"ma{n}"] = _ma(c, n)
    dif = _ema(c, 12) - _ema(c, 26)
    dea = _ema(np.nan_to_num(dif), 9)
    f["dif"], f["dea"] = dif, dea
    f["macd_hist"] = (dif - dea) * 2
    # RSI14
    delta = np.diff(c, prepend=c[0])
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    ag = _ma(gain, 14)
    al = _ma(loss, 14)
    with np.errstate(divide="ignore", invalid="ignore"):
        f["rsi14"] = 100 - 100 / (1 + ag / np.where(al > 0, al, np.nan))
    # 量比
    f["vol_ma5"] = _ma(v, 5)
    with np.errstate(divide="ignore", invalid="ignore"):
        f["vol_ratio5"] = v / np.where(f["vol_ma5"] > 0, f["vol_ma5"], np.nan)
    # 新高 / 涨停
    f["new_high60"] = np.array([h[max(0, i - 59):i + 1].max() if i >= 59 else np.nan for i in range(len(h))])
    f["limit_up"] = (b["pct"] > 9.5).astype(float)
    f["ma_align"] = ((f["ma5"] > f["ma10"]) & (f["ma10"] > f["ma20"]) & (f["ma20"] > f["ma60"])).astype(float)
    return f


# ── 策略模板（META + entry/exit 规则）───────────────────────────────────────
def _cross_up(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    pa = np.concatenate([[np.nan], a[:-1]])
    pb = np.concatenate([[np.nan], b[:-1]])
    return (a > b) & (pa <= pb)


def _cross_down(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    pa = np.concatenate([[np.nan], a[:-1]])
    pb = np.concatenate([[np.nan], b[:-1]])
    return (a < b) & (pa >= pb)


STRATEGIES: Dict[str, Dict[str, Any]] = {
    "macd_golden": {
        "name": "MACD 金叉放量",
        "entry": lambda f, b: _cross_up(f["dif"], f["dea"]) & (f["vol_ratio5"] >= 1.5),
        "exit": lambda f, b: _cross_down(f["dif"], f["dea"]),
    },
    "ma_golden": {
        "name": "均线金叉",
        "entry": lambda f, b: _cross_up(f["ma5"], f["ma20"]),
        "exit": lambda f, b: _cross_down(f["ma5"], f["ma20"]),
    },
    "bull_alignment": {
        "name": "多头排列",
        "entry": lambda f, b: (f["ma_align"] > 0) & (b["pct"] > 1) & (f["vol_ratio5"] >= 1.2),
        "exit": lambda f, b: f["ma5"] < f["ma20"],
    },
    "breakout_high60": {
        "name": "60 日新高突破",
        "entry": lambda f, b: (b["close"] >= f["new_high60"] * 0.995) & (f["vol_ratio5"] >= 1.3),
        "exit": lambda f, b: f["ma20"] < 0,
    },
    "pullback_ma20": {
        "name": "回踩 MA20 反弹",
        "entry": lambda f, b: (f["ma20"] > f["ma60"]) & (b["close"] <= f["ma20"] * 1.02) & (b["close"] > f["ma20"] * 0.97)
                              & (b["pct"] > 0),
        "exit": lambda f, b: b["close"] < f["ma20"] * 0.95,
    },
    "oversold_reversal": {
        "name": "超跌反转",
        "entry": lambda f, b: (f["rsi14"] < 30) & (b["pct"] > 2),
        "exit": lambda f, b: f["rsi14"] > 55,
    },
    "platform_breakout": {
        "name": "平台突破",
        "entry": lambda f, b: (b["close"] > _ma(b["high"], 60) * 1.0) & (f["vol_ratio5"] >= 1.5),
        "exit": lambda f, b: b["close"] < f["ma20"],
    },
    "limit_up_momentum": {
        "name": "涨停动量",
        "entry": lambda f, b: (f["limit_up"] > 0),
        "exit": lambda f, b: f["ma5"] < f["ma10"],
    },
}


# ── 回测 / 扫描 ─────────────────────────────────────────────────────────────
def _codes(limit: int) -> List[str]:
    try:
        from data import strategies as S
        return [str(r.get("code"))[-6:] for r in S.snapshot()][:limit]
    except Exception:
        return []


def backtest(name: str, limit: int = 300, hold: int = 5, max_hold: int = 20) -> Dict[str, Any]:
    st = STRATEGIES.get(name)
    if not st:
        return {"ok": False, "error": f"未知策略 {name}，可选 {list(STRATEGIES)}"}
    codes = _codes(limit)
    data = {}
    for c in codes:
        b = _load(c, 400)
        if b:
            data[c] = (b, features(b))
    if len(data) < 40:
        return {"ok": False, "error": "样本不足"}
    # 统一日期轴（用第一只的 dates 尾部；按各票自身对齐）
    base_dates = next(iter(data.values()))[0]["dates"]
    di = {c: {d: i for i, d in enumerate(b["dates"])} for c, (b, _) in data.items()}
    rets, benches, hit, nper = [], [], [], 0
    for d in base_dates[80:-max_hold - 1:hold]:
        picks = []
        for c, (b, f) in data.items():
            i = di[c].get(d)
            if i is None or i < 60 or i + max_hold >= len(b["close"]):
                continue
            try:
                if st["entry"](f, b)[i]:
                    picks.append((c, i))
            except Exception:
                continue
        if not picks:
            continue
        pr = []
        for c, i in picks:
            b = data[c][0]
            # 持有到出场或 max_hold
            j = i + 1
            while j < i + max_hold and j < len(b["close"]) and not st["exit"](data[c][1], b)[j]:
                j += 1
            buy = b["open"][i + 1] if i + 1 < len(b["open"]) else None
            sell = b["open"][j] if j < len(b["open"]) else None
            if buy and sell and buy > 0:
                pr.append((sell * (1 - COST_SELL)) / (buy * (1 + COST_BUY)) - 1)
        if not pr:
            continue
        rets.append(float(np.mean(pr)))
        nper += 1
        hit.append(sum(1 for x in pr if x > 0) / len(pr))
    if not rets:
        return {"ok": True, "strategy": name, "periods": 0, "note": "样本期无信号"}
    r = np.asarray(rets)
    cum = np.cumprod(1 + r)
    peak = np.maximum.accumulate(cum)
    wins = r[r > 0]
    losses = r[r < 0]
    pf = float(wins.sum() / abs(losses.sum())) if len(losses) and losses.sum() != 0 else None
    return {"ok": True, "strategy": name, "name": st["name"], "periods": len(r),
            "profitFactor": round(pf, 2) if pf is not None else None,
            "avgWin": round(float(wins.mean()) * 100, 2) if len(wins) else None,
            "avgLoss": round(float(losses.mean()) * 100, 2) if len(losses) else None,
            "tradeCount": int(len(r)),
            "avgRet": round(float(r.mean()) * 100, 3), "hitRate": round(float(np.mean(hit)) * 100, 1),
            "annRet": round(float(cum[-1] ** (244 / hold / len(r)) - 1) * 100, 2),
            "maxDD": round(float(np.min(cum / peak - 1)) * 100, 2),
            "cumRet": round(float(cum[-1] - 1) * 100, 2),
            "note": "信号日等权、T+1开盘买、持有到出场或 20 日、扣费；基准未严格对齐"}


def scan(name: str, limit: int = 800) -> Dict[str, Any]:
    st = STRATEGIES.get(name)
    if not st:
        return {"ok": False, "error": f"未知策略 {name}"}
    codes = _codes(limit)
    hits = []
    for c in codes:
        b = _load(c, 400)
        if not b:
            continue
        f = features(b)
        try:
            if st["entry"](f, b)[-1]:
                hits.append({"code": c, "close": round(float(b["close"][-1]), 2),
                             "pct": round(float(b["pct"][-1]), 2)})
        except Exception:
            continue
    return {"ok": True, "strategy": name, "scanned": len(codes), "hits": len(hits), "items": hits}


def list_strategies() -> Dict[str, Any]:
    return {"ok": True, "strategies": [{"id": k, "name": v["name"]} for k, v in STRATEGIES.items()]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="TSP 矩阵策略引擎（轻量移植）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    bt = sub.add_parser("backtest")
    bt.add_argument("name")
    bt.add_argument("--codes", type=int, default=300)
    bt.add_argument("--hold", type=int, default=5)
    sc = sub.add_parser("scan")
    sc.add_argument("name")
    sc.add_argument("--limit", type=int, default=800)
    a = ap.parse_args(argv)
    if a.cmd == "list":
        out = list_strategies()
    elif a.cmd == "backtest":
        out = backtest(a.name, a.codes, a.hold)
    else:
        out = scan(a.name, a.limit)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

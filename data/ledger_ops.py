# -*- coding: utf-8 -*-
r"""data/ledger_ops.py — 归因运营层：live 排行榜 / 月度权重 / DSH精选纸面跟踪（R781）

■ 三件事
  1) ranking()      源排行榜：历史归因（hist）+ live 归因（signal_ledger 已结算记录），并检测漂移
  2) auto_weights() 按排名生成投票权重 → logs/cache/source_weights.json（≤45 天有效）
  3) paper_track()  DSH精选 等权纸面净值：逐期结算，存 logs/paper_track.json

■ 用法
  python -X utf8 -m data.ledger_ops --ranking --json
  python -X utf8 -m data.ledger_ops --weights --json
  python -X utf8 -m data.ledger_ops --paper --json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE = BASE / "logs" / "cache"
PAPER = BASE / "logs" / "paper_track.json"


def _hist_ranking(horizon: int = 5) -> List[Dict[str, Any]]:
    try:
        from data import signal_ledger as L
        ev = L.evaluate(horizon=horizon)
        rows = [s for s in ev.get("sources") or []
                if str(s.get("source", "")).startswith("HIST:") and s.get("avgExcess") is not None]
        rows.sort(key=lambda s: -(s.get("avgExcess") or 0))
        return rows
    except Exception:
        return []


def ranking(horizon: int = 5) -> Dict[str, Any]:
    """源排行榜：hist 为主；live 数据足够时给漂移。"""
    hist = _hist_ranking(horizon)
    live: List[Dict[str, Any]] = []
    try:
        from data import signal_ledger as L
        ev = L.evaluate(horizon=horizon)
        # 只取历史源以外的（live 源）——当前 evaluate 会把 hist 也混进来，这里用日期判断不可行
        live = [s for s in ev.get("sources") or [] if not str(s.get("source", "")).startswith("HIST:")]
    except Exception:
        live = []
    drift = None
    if live and hist:
        live_map = {s["source"]: s.get("avgExcess") for s in live if s.get("avgExcess") is not None}
        hist_map = {s["source"].replace("HIST:", ""): s.get("avgExcess") for s in hist}
        common = set(hist_map) & set(live_map)
        if common:
            drift = [{"source": k, "histExcess": hist_map[k], "liveExcess": live_map[k],
                      "delta": round((live_map[k] or 0) - (hist_map[k] or 0), 3)} for k in sorted(common)]
    return {"ok": True, "horizon": horizon, "hist": hist, "live": live, "drift": drift,
            "note": "hist=2016–2026 回测归因；live 需每日 ledger 累积 ≥5 个结算期才可用"}


def auto_weights(horizon: int = 5, clip_lo: float = 0.1, clip_hi: float = 1.5) -> Dict[str, Any]:
    """按历史归因超额生成权重：w = 1 + excess*5，裁剪到 [0.1,1.5]；写缓存。"""
    hist = _hist_ranking(horizon)
    if not hist:
        return {"ok": False, "error": "没有可用的历史归因"}
    weights: Dict[str, float] = {}
    for s in hist:
        name = str(s["source"]).replace("HIST:", "")
        ex = s.get("avgExcess") or 0.0
        w = max(clip_lo, min(clip_hi, 1.0 + ex * 5.0))
        weights[name] = round(w, 2)
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / "source_weights.json"
    payload = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "horizon": horizon,
               "weights": weights, "basis": {s["source"].replace("HIST:", ""): s.get("avgExcess") for s in hist}}
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "path": str(p), "weights": weights, "updated": payload["updated"]}


def _px(date: str, code: str) -> Optional[float]:
    """取某日收盘（近似复权）。"""
    try:
        from data import sf_backtest as SF
        v = SF.adjust_prices(SF.load_day(code))
        if not v:
            return None
        di = {int(x): i for i, x in enumerate(v["dates"])}
        i = di.get(int(date.replace("-", "")))
        if i is None:
            cand = [k for k in di if k <= int(date.replace("-", ""))]
            if not cand:
                return None
            i = di[max(cand)]
        return float(v["close"][i])
    except Exception:
        return None


def paper_track(horizon: int = 5) -> Dict[str, Any]:
    """DSH精选 等权纸面净值：每期 T+1 开盘买 → T+horizon 开盘卖（用 close 近似）。"""
    state: Dict[str, Any] = {"periods": [], "nav": 1.0}
    try:
        if PAPER.exists():
            state = json.loads(PAPER.read_text(encoding="utf-8"))
    except Exception:
        pass
    done = {p["date"] for p in state.get("periods") or []}
    files = sorted((BASE / "logs" / "signal_ledger").glob("20??-??-??.json"))
    added = 0
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not d.get("unified") or d["date"] in done:
            continue
        # 结算：需要 date 之后 horizon 个交易日的价格；用近似：date+7 自然日
        from datetime import timedelta
        try:
            dt = datetime.strptime(d["date"], "%Y-%m-%d")
        except Exception:
            continue
        settle = (dt + timedelta(days=horizon * 2)).strftime("%Y-%m-%d")
        if settle > datetime.now().strftime("%Y-%m-%d"):
            continue  # 尚未到结算日
        rets = []
        for c in d["unified"]:
            p0, p1 = _px(d["date"], c), _px(settle, c)
            if p0 and p1 and p0 > 0:
                rets.append(p1 / p0 - 1)
        if len(rets) < 5:
            continue
        r = sum(rets) / len(rets)
        state.setdefault("periods", []).append({"date": d["date"], "n": len(rets), "ret": round(r, 5)})
        state["nav"] = round(float(state["nav"]) * (1 + r), 6)
        added += 1
    state["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    state["nav"] = round(float(state.get("nav") or 1.0), 6)
    PAPER.parent.mkdir(parents=True, exist_ok=True)
    PAPER.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    ps = state.get("periods") or []
    return {"ok": True, "path": str(PAPER), "periods": len(ps), "added": added,
            "nav": state["nav"], "cumRet": round((state["nav"] - 1) * 100, 3),
            "avgRet": round(100 * sum(p["ret"] for p in ps) / len(ps), 3) if ps else None,
            "winRate": round(100 * sum(1 for p in ps if p["ret"] > 0) / len(ps), 1) if ps else None,
            "note": "纸面跟踪（close 近似、未扣费）；样本少时不具统计意义"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="归因运营层")
    ap.add_argument("--ranking", action="store_true")
    ap.add_argument("--weights", action="store_true")
    ap.add_argument("--paper", action="store_true")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.weights:
        out = auto_weights(a.horizon)
    elif a.paper:
        out = paper_track(a.horizon)
    else:
        out = ranking(a.horizon)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

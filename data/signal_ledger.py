# -*- coding: utf-8 -*-
r"""data/signal_ledger.py — 各源选股命中落盘 + 事后归属评估

■ 目的
  四端选股（DSH/通达信/东财/同花顺）在 `select_unified` 里统一投票，但「哪个源更准」没有证据。
  本模块每天把各源命中写盘（JSONL），事后按前向收益做归因，才能回答：
    - 哪个源胜率/超额更高？
    - 多源投票（≥2 源）是否真的优于单源？

■ 口径
  - 命中记录：`logs/signal_ledger/YYYY-MM-DD.json`（date, sources{name:[codes]}, unified, watch）
  - 收益：T+1 开盘买入 → T+1+horizon 开盘卖出，价格用 vipdoc .day + 跳空近似复权（同 sf_backtest）
  - 基准：沪深300 指数同区间收益
  - 超额 = 组合等权收益 − 基准

■ 用法
  python -X utf8 -m data.signal_ledger --record --json
  python -X utf8 -m data.signal_ledger --evaluate --horizon 5 --json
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

LEDGER = BASE / "logs" / "signal_ledger"


def _collect() -> Dict[str, List[str]]:
    """复用统一层的采集：{source: [codes]}"""
    try:
        from data import select_unified as SU
        src = SU.collect()
        return {k: sorted(v.keys()) for k, v in src.items()}
    except Exception:
        return {}


def record(date: str = "") -> Dict[str, Any]:
    d = date or datetime.now().strftime("%Y-%m-%d")
    src = _collect()
    uni, watch = [], []
    try:
        from data import select_unified as SU
        u = SU.build()
        uni = [p["code"] for p in u.get("picks") or []]
        watch = [p["code"] for p in u.get("watch") or []]
    except Exception:
        pass
    payload = {"date": d, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "sources": src, "unified": uni, "watch": watch,
               "counts": {k: len(v) for k, v in src.items()}}
    LEDGER.mkdir(parents=True, exist_ok=True)
    p = LEDGER / f"{d}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "date": d, "path": str(p), "sources": len(src),
            "unified": len(uni), "counts": payload["counts"]}


_LOAD_CACHE: Dict[str, Any] = {}


def _series() -> Dict[str, Any]:
    from data import sf_backtest as SF

    def load(code: str):
        if code not in _LOAD_CACHE:
            d = SF.load_day(code)
            _LOAD_CACHE[code] = SF.adjust_prices(d) if d else None
        return _LOAD_CACHE[code]

    return {"load": load, "adjust": SF.adjust_prices}


def _fwd_ret(v: Dict[str, Any], date: str, horizon: int) -> Optional[float]:
    """T+1 开盘买 → T+1+horizon 开盘卖（跳空近似复权）。"""
    di = {int(x): i for i, x in enumerate(v["dates"])}
    d0 = int(date.replace("-", ""))
    i = di.get(d0)
    if i is None:
        # 取最近一个 <= 该日的交易日
        cand = [k for k in di if k <= d0]
        if not cand:
            return None
        i = di[max(cand)]
    if i + 1 + horizon >= len(v["open"]):
        return None
    buy, sell = float(v["open"][i + 1]), float(v["open"][i + 1 + horizon])
    if buy <= 0 or sell <= 0:
        return None
    return sell / buy - 1


def evaluate(horizon: int = 5, since: str = "", json_out: bool = False) -> Dict[str, Any]:
    hist: Dict[str, List[Dict[str, Any]]] = {}
    for hf in sorted(LEDGER.glob("hist_*.jsonl")):
        nm = "HIST:" + hf.stem[5:]
        rows = []
        try:
            for line in hf.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        except Exception:
            continue
        if rows:
            hist[nm] = rows
    files = sorted(LEDGER.glob("*.json"))
    if since:
        files = [f for f in files if f.stem >= since]
    SF = _series()
    idx = SF["adjust"](SF["load"]("000300"))
    # 基准：指数同区间
    def bench(date: str) -> Optional[float]:
        di = {int(x): i for i, x in enumerate(idx["dates"])}
        d0 = int(date.replace("-", ""))
        i = di.get(d0)
        if i is None:
            cand = [k for k in di if k <= d0]
            if not cand:
                return None
            i = di[max(cand)]
        if i + 1 + horizon >= len(idx["open"]):
            return None
        b, s = float(idx["open"][i + 1]), float(idx["open"][i + 1 + horizon])
        return s / b - 1 if b > 0 else None

    per_source: Dict[str, Dict[str, List[float]]] = {}
    unified_rets: List[float] = []
    bench_rets: List[float] = []
    evaluated_dates = []
    entries: List[Dict[str, Any]] = []
    for f in files:
        try:
            entries.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    for nm, rows in hist.items():
        for r in rows:
            entries.append({"date": str(r["date"]), "sources": {nm: r.get("codes") or []}, "unified": []})
    for d in entries:
        b = bench(d["date"])
        horizon_ok = []
        for name, codes in (d.get("sources") or {}).items():
            rets = []
            for c in codes:
                p = SF["load"](c)
                if not p:
                    continue
                r = _fwd_ret(p, d["date"], horizon)
                if r is not None:
                    rets.append(r)
            if rets:
                avg = sum(rets) / len(rets)
                per_source.setdefault(name, {"rets": [], "ex": [], "n": 0})
                per_source[name]["rets"].append(avg)
                per_source[name]["ex"].append(avg - (b or 0.0))
                per_source[name]["n"] += 1
                horizon_ok.append(name)
        if horizon_ok:
            ur = []
            for c in (d.get("unified") or []):
                p = SF["load"](c)
                if p:
                    r = _fwd_ret(p, d["date"], horizon)
                    if r is not None:
                        ur.append(r)
            if ur:
                unified_rets.append(sum(ur) / len(ur))
                bench_rets.append(b or 0.0)
                evaluated_dates.append(d["date"])
    rows = []
    for name, v in sorted(per_source.items(), key=lambda kv: -len(kv[1]["rets"])):
        rs = v["rets"]
        ex = v.get("ex") or []
        rows.append({"source": name, "periods": len(rs),
                     "avgRet": round(100 * sum(rs) / len(rs), 3) if rs else None,
                     "avgExcess": round(100 * sum(ex) / len(ex), 3) if ex else None,
                     "hitRate": round(100 * sum(1 for x in ex if x > 0) / len(ex), 1) if ex else None})
    out = {"ok": True, "horizon": horizon, "dates": evaluated_dates,
           "datesCount": len(evaluated_dates), "sources": rows,
           "unified": {"periods": len(unified_rets),
                       "avgRet": round(100 * sum(unified_rets) / len(unified_rets), 3) if unified_rets else None,
                       "avgBench": round(100 * sum(bench_rets) / len(bench_rets), 3) if bench_rets else None}}
    if out["unified"]["avgRet"] is not None and out["unified"]["avgBench"] is not None:
        out["unified"]["avgExcess"] = round(out["unified"]["avgRet"] - out["unified"]["avgBench"], 3)
    if not evaluated_dates:
        out["note"] = "还没有可评估的记录（需要 T+horizon 之后的数据；记录会随每日流水线累积）"
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="选股命中落盘/归因")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--evaluate", action="store_true")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--since", default="")
    ap.add_argument("--date", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = record(a.date) if a.record else evaluate(a.horizon, a.since, a.json)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

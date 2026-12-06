# -*- coding: utf-8 -*-
r"""tools/calibrate_finvalue.py — 用已知股票反推 FINVALUE(id) 字段含义

■ 思路
  TDX 的 FINVALUE(1..N) 没有官方字段表。用 3 只已知股票（毛利率/股本/利润差异大）的
  FINANCE() 值作为“标准答案”，逐个 id 比对，全部 3 只都对上的 id 才认。

  标准答案（FINANCE）：
    FINANCE(1)  总股本(股)      FINANCE(28) 净利润
    FINANCE(31) 营业总收入      FINANCE(33) 每股收益(EPS)
    FINANCE(34) 每股净资产(BPS)
  派生：净资产 = BPS × 总股本；ROE = 净利润 / 净资产 × 100

■ 用法
  python -X utf8 tools/calibrate_finvalue.py --json
  python -X utf8 tools/calibrate_finvalue.py --max-id 200 --tol 0.02
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
TQ_DIR = Path(r"C:\new_tdx64\PYPlugins\sys")
sys.path.insert(0, str(TQ_DIR))

STOCKS = ["600519.SH", "000001.SZ", "600300.SH"]
CACHE = BASE / "logs" / "cache" / "finvalue_map.json"


def _tq():
    import tqcenter as T
    t = T.tq
    t.initialize(str(TQ_DIR / "tqcenter.py"))
    return t


def _num(x: Any) -> float:
    try:
        return float(x)
    except Exception:
        return 0.0


def dump(t, max_id: int, chunk: int = 50) -> Dict[str, Dict[int, float]]:
    """分块取 FINVALUE（一次 200 个字段会超长导致返回空）。"""
    out: Dict[str, Dict[int, float]] = {c: {} for c in STOCKS}
    for start in range(1, max_id + 1, chunk):
        ids = list(range(start, min(start + chunk, max_id + 1)))
        src = "\n".join(f"V{i}:FINVALUE({i});" for i in ids)
        for code in STOCKS:
            r = t.formula_by_src(formula_src=src, stock_list=[code], stock_period="1d",
                                 count=1, return_count=1)
            item = (r or {}).get(code) or {}
            for k, v in item.items():
                if str(k).startswith("V"):
                    try:
                        out[code][int(str(k)[1:])] = _num(v[-1] if isinstance(v, list) and v else v)
                    except Exception:
                        continue
    return out


def targets(t) -> Dict[str, Dict[str, float]]:
    src = "SH:FINANCE(1); NP:FINANCE(28); REV:FINANCE(31); EPS:FINANCE(33); BPS:FINANCE(34);"
    out: Dict[str, Dict[str, float]] = {}
    for code in STOCKS:
        r = t.formula_by_src(formula_src=src, stock_list=[code], stock_period="1d", count=1, return_count=1)
        item = (r or {}).get(code) or {}
        v = {k: _num(x[-1] if isinstance(x, list) and x else x) for k, x in item.items()}
        eq = v["BPS"] * v["SH"]
        out[code] = {"shares": v["SH"], "netProfit": v["NP"], "revenue": v["REV"],
                     "eps": v["EPS"], "bps": v["BPS"], "equity": eq,
                     "roe": (v["NP"] / eq * 100) if eq else 0.0}
    return out


def match(values: Dict[str, Dict[int, float]], tgt: Dict[str, Dict[str, float]],
          tol: float = 0.02) -> Dict[str, List[int]]:
    hits: Dict[str, List[int]] = {k: [] for k in ("shares", "netProfit", "revenue", "eps", "bps", "equity", "roe")}
    ids = sorted(set().union(*[set(v) for v in values.values()]))
    for i in ids:
        for key in hits:
            ok = True
            for code in STOCKS:
                want = tgt[code][key]
                got = values[code].get(i, 0.0)
                if want == 0 or got == 0:
                    ok = False
                    break
                if abs(got - want) / abs(want) > tol:
                    ok = False
                    break
            if ok:
                hits[key].append(i)
    return hits


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FINVALUE 字段表校准")
    ap.add_argument("--max-id", type=int, default=200)
    ap.add_argument("--tol", type=float, default=0.02)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    t = _tq()
    try:
        vals = dump(t, a.max_id)
        tgt = targets(t)
    finally:
        try:
            t.close()
        except Exception:
            pass
    hits = match(vals, tgt, a.tol)
    out = {"ok": True, "stocks": STOCKS, "maxId": a.max_id, "tol": a.tol,
           "targets": tgt, "matches": hits}
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("标准答案：")
        for code in STOCKS:
            v = tgt[code]
            print(f"  {code}: 股本 {v['shares']:.4g} 净利 {v['netProfit']:.4g} 营收 {v['revenue']:.4g} "
                  f"EPS {v['eps']:.2f} BPS {v['bps']:.2f} 净资产 {v['equity']:.4g} ROE {v['roe']:.2f}%")
        print("\n匹配到的 FINVALUE id：")
        for key, ids in hits.items():
            print(f"  {key:10s}: {ids}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

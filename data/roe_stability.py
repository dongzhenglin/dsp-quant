# -*- coding: utf-8 -*-
r"""data/roe_stability.py — 五年 ROE 稳定性（防周期股价值陷阱）

■ 为什么
  源码「质量价值轮动」的 L2b 层：只看当期 ROE 会把周期顶点（如锂矿、航运）当成便宜。
  需要过去 5 年年报 ROE 的 **均值 / 最低值 / 变异系数(CV)**：
      mean ≥ 8%，min ≥ 0，CV ≤ 0.25

■ 数据
  东财 datacenter `RPT_F10_FINANCE_MAINFINADATA`（主要财务指标），字段 ROEJQ=加权ROE、REPORT_DATE、REPORT_TYPE。
  只取年报（REPORT_DATE 以 -12-31 结尾），逐票一次请求（约 0.1–0.3s）。

■ 用法
  python -X utf8 -m data.roe_stability --codes 600300,600519 --json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import em_bridge as EM  # noqa: E402

_LAST = [0.0]
_MIN_INTERVAL = 1.2   # 东财 datacenter 限流：相邻请求至少间隔 1.2s


def _throttle() -> None:
    import time as _t
    gap = _t.time() - _LAST[0]
    if gap < _MIN_INTERVAL:
        _t.sleep(_MIN_INTERVAL - gap)
    _LAST[0] = _t.time()


CACHE = BASE / "logs" / "cache" / "roe_stability.json"


def _cache_load() -> Dict[str, Any]:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cache_save(d: Dict[str, Any]) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def cached(code: str) -> Optional[Dict[str, Any]]:
    return _cache_load().get(str(code)[-6:])


def refresh(codes: List[str], years: int = 6) -> Dict[str, Any]:
    """慢速抓取并写入缓存（建议盘后/夜间跑，1.2s 间隔）。"""
    d = _cache_load()
    got = 0
    for c in codes:
        try:
            s = stability(c, years)
        except Exception:
            s = None
        if s:
            d[s["code"]] = s
            got += 1
    _cache_save(d)
    return {"fetched": got, "total": len(codes), "cacheSize": len(d)}


def roe_series(code: str, years: int = 6) -> List[Dict[str, Any]]:
    import time as _t
    c6 = str(code)[-6:]
    rows = []
    for attempt in range(4):
        _throttle()
        try:
            d = EM._dc("RPT_F10_FINANCE_MAINFINADATA",
                       columns="SECURITY_CODE,REPORT_DATE,REPORT_TYPE,ROEJQ",
                       filter_=f'(SECURITY_CODE="{c6}")', page=1, size=80, sort_column="REPORT_DATE")
            rows = ((d.get("result") or {}).get("data") or [])
        except Exception:
            rows = []
        if rows:
            break
        _t.sleep(2.0 * (attempt + 1))
    if not rows:
        return []
    out = []
    for r in rows:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        if not rd.endswith("-12-31"):
            continue
        v = r.get("ROEJQ")
        if v is None:
            continue
        out.append({"date": rd, "roe": float(v)})
    out.sort(key=lambda x: x["date"])
    return out[-years:]


def stability(code: str, years: int = 6, min_n: int = 4) -> Optional[Dict[str, Any]]:
    s = roe_series(code, years)
    if len(s) < min_n:
        return None
    vals = [x["roe"] for x in s]
    mean = statistics.mean(vals)
    sd = statistics.pstdev(vals)
    return {"code": str(code)[-6:], "n": len(vals), "mean": round(mean, 2), "min": round(min(vals), 2),
            "max": round(max(vals), 2), "cv": round(sd / abs(mean), 3) if mean else None,
            "years": [x["date"][:4] for x in s]}


def batch(codes: List[str], years: int = 6, min_n: int = 4) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for c in codes:
        try:
            s = stability(c, years, min_n)
        except Exception:
            s = None
        if s:
            out[s["code"]] = s
    return out


def is_stable(s: Dict[str, Any], min_mean: float = 8.0, min_floor: float = 0.0,
              max_cv: float = 0.25) -> bool:
    if not s:
        return False
    if s["mean"] < min_mean or s["min"] < min_floor:
        return False
    cv = s.get("cv")
    return cv is None or cv <= max_cv


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="五年 ROE 稳定性（东财年报口径）")
    ap.add_argument("--codes", required=True)
    ap.add_argument("--years", type=int, default=6)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    codes = [c.strip() for c in a.codes.replace("，", ",").split(",") if c.strip()]
    out = batch(codes, a.years)
    print(json.dumps({"ok": True, "n": len(out), "data": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

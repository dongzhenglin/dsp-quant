# -*- coding: utf-8 -*-
r"""data/gpcw.py — 通达信「专业财务数据」gpcw*.dat 解析（离线、全历史）

■ 文件格式（实测 20251231 反推）
  头 20 字节：<7H> = (ver=1, field_count=607, ?, n_stocks, 0, index_size=11, record_bytes=2632)
  索引：n_stocks × 11 字节 = 6 字节 ASCII 代码 + 1 字节 0 + 4 字节 uint32(该股数据块绝对偏移)
  数据：每股票 record_bytes = 2632 → 658 个 float32（小端）

■ 已校准字段（用 600519/000001/600300 与 FINANCE 对照）
  f0  = 基本每股收益(EPS)
  f3  = 每股净资产(BPS)
  f2  = 每股营业总收入（近似）
  f63 = 总股本(股)
  ROE = f0 / f3 × 100   ← 三点验证：33.6% / 8.9% / 9.4%（2025 年报）

■ 用法
  python -X utf8 -m data.gpcw --code 600300 --json
  python -X utf8 -m data.gpcw --build-cache --years 8 --json
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CW_DIR = Path(r"C:\new_tdx64\vipdoc\cw")
HEADER = 20
IDX = 11


def periods() -> List[str]:
    out = []
    for p in CW_DIR.glob("gpcw*.dat"):
        s = p.stem[4:]
        if len(s) == 8 and p.stat().st_size > 1000:
            out.append(s)
    return sorted(out)


def read_period(period: str) -> Dict[str, Dict[str, float]]:
    """读某一期（YYYYMMDD）→ {code6: {eps, bps, roe, shares, rev_ps}}"""
    p = CW_DIR / f"gpcw{period}.dat"
    try:
        raw = p.read_bytes()
    except OSError:
        return {}
    if len(raw) < HEADER + IDX:
        return {}
    ver, fcount, _a, n, _c, _d, reclen = struct.unpack_from("<7H", raw, 0)
    if reclen < 4 or reclen > 10000 or n <= 0:
        return {}
    floats = reclen // 4
    out: Dict[str, Dict[str, float]] = {}
    fmt = "<%df" % floats
    for i in range(n):
        off = HEADER + i * IDX
        if off + IDX > len(raw):
            break
        code = raw[off:off + 6].decode("ascii", "ignore")
        if not code.isdigit():
            continue
        data_off = struct.unpack_from("<I", raw, off + 7)[0]
        if data_off + reclen > len(raw):
            continue
        try:
            vals = struct.unpack_from(fmt, raw, data_off)
        except struct.error:
            continue
        eps, bps = vals[0], vals[3]
        roe = (eps / bps * 100) if bps else None
        eq, asset = vals[71], vals[72]
        cost, rev = vals[74], vals[97]
        gm = (1 - cost / rev) * 100 if (rev and rev > 0 and cost >= 0) else None
        out[code] = {"eps": eps, "bps": bps, "roe": roe, "shares": vals[63],
                     "rev_ps": vals[2], "equity": eq, "assets": asset,
                     "debt_ratio": (1 - eq / asset) * 100 if asset else None,
                     "gross_margin": gm, "revenue": rev, "cost": cost}
    return out


def history(code: str, years: int = 8) -> List[Dict[str, Any]]:
    """某股票近 N 年年报 ROE 序列（只取 12-31 期）。"""
    c6 = str(code)[-6:]
    ps = [p for p in periods() if p.endswith("1231")][-years:]
    out = []
    for p in ps:
        d = read_period(p).get(c6)
        if d and d.get("roe") is not None:
            out.append({"period": p, "roe": round(d["roe"], 2), "eps": round(d["eps"], 3),
                        "bps": round(d["bps"], 3)})
    return out


def stability(code: str, years: int = 8, min_n: int = 4) -> Optional[Dict[str, Any]]:
    h = history(code, years)
    if len(h) < min_n:
        return None
    import statistics
    vals = [x["roe"] for x in h]
    mean = statistics.mean(vals)
    sd = statistics.pstdev(vals)
    return {"code": str(code)[-6:], "n": len(vals), "mean": round(mean, 2), "min": round(min(vals), 2),
            "max": round(max(vals), 2), "cv": round(sd / abs(mean), 3) if mean else None,
            "years": [x["period"][:4] for x in h]}


def quality_map(years: int = 8) -> Dict[str, Dict[str, Any]]:
    """{code: {"roe": {year: roe}, "debt": latest_debt_ratio}} —— 供回测做 point-in-time 质量因子。"""
    ps = [p for p in periods() if p.endswith("1231")][-years:]
    per = {p: read_period(p) for p in ps}
    codes = set()
    for p in ps:
        codes |= set(per[p].keys())
    out: Dict[str, Dict[str, Any]] = {}
    for c in codes:
        roe_by_year = {}
        debt = None
        for p in ps:
            d = per[p].get(c)
            if not d:
                continue
            y = p[:4]
            if d.get("roe") is not None:
                roe_by_year[y] = round(d["roe"], 2)
            if d.get("debt_ratio") is not None:
                debt = round(d["debt_ratio"], 2)
        if roe_by_year:
            out[c] = {"roe": roe_by_year, "debt": debt}
    return out


def quarterly_map(quarters: int = 12) -> Dict[str, Dict[str, float]]:
    """{code: {period: 累计ROE}}，取最近 N 个季度（含年报期）。"""
    ps = [p for p in periods()][-quarters:]
    per = {p: read_period(p) for p in ps}
    codes = set()
    for p in ps:
        codes |= set(per[p].keys())
    out: Dict[str, Dict[str, float]] = {}
    for c in codes:
        d = {}
        for p in ps:
            v = per[p].get(c)
            if v and v.get("roe") is not None:
                d[p] = round(v["roe"], 2)
        if d:
            out[c] = d
    return out


def build_quarterly_cache(quarters: int = 12) -> Dict[str, Any]:
    import json as _j
    data = quarterly_map(quarters)
    path = BASE / "logs" / "cache" / "quarterly_roe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_j.dumps(data, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "stocks": len(data), "quarters": quarters, "path": str(path)}


def build_cache(years: int = 8, limit: int = 0) -> Dict[str, Any]:
    """全市场写入 logs/cache/roe_stability.json（供策略 L2b 直接读）。"""
    cache_path = BASE / "logs" / "cache" / "roe_stability.json"
    old: Dict[str, Any] = {}
    try:
        old = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    ps = [p for p in periods() if p.endswith("1231")][-years:]
    per = {p: read_period(p) for p in ps}
    codes = set()
    for p in ps:
        codes |= set(per[p].keys())
    if limit:
        codes = sorted(codes)[:limit]
    got = 0
    for c in codes:
        vals = []
        for p in ps:
            d = per[p].get(c)
            if d and d.get("roe") is not None:
                vals.append(round(d["roe"], 2))
        if len(vals) < 4:
            continue
        import statistics
        mean = statistics.mean(vals)
        sd = statistics.pstdev(vals)
        last = per[ps[-1]].get(c) or {}
        old[c] = {"code": c, "n": len(vals), "mean": round(mean, 2), "min": round(min(vals), 2),
                  "max": round(max(vals), 2), "cv": round(sd / abs(mean), 3) if mean else None,
                  "years": [p[:4] for p in ps][-len(vals):], "src": "gpcw",
                  "debt": round(last["debt_ratio"], 2) if last.get("debt_ratio") is not None else None,
                  "gm": round(last["gross_margin"], 2) if last.get("gross_margin") is not None else None,
                  "roeByYear": {p[:4]: round(per[p][c]["roe"], 2) for p in ps
                                if c in per[p] and per[p][c].get("roe") is not None}}
        got += 1
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "periods": ps, "stocks": len(codes), "written": got, "cacheSize": len(old)}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="gpcw 专业财务解析")
    ap.add_argument("--code", default="")
    ap.add_argument("--years", type=int, default=8)
    ap.add_argument("--build-cache", action="store_true")
    ap.add_argument("--build-quarterly", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.build_quarterly:
        out = build_quarterly_cache(12)
    elif a.build_cache:
        out = build_cache(a.years, a.limit)
    elif a.code:
        c = a.code[-6:]
        out = {"ok": True, "code": c, "history": history(c, a.years), "stability": stability(c, a.years)}
    else:
        out = {"ok": True, "periods": len(periods()), "latest": periods()[-5:] if periods() else []}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

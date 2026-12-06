# -*- coding: utf-8 -*-
r"""data/factor_audit.py — 因子体检 / 评测 / 净化（R787）

■ 覆盖因子（与生产策略一致）
  价格类：mom5 mom20 mom60 vol20 vol60 boll_z
  估值类：pe pb mcap
  基本面：roe growth(EPS同比) revGrowth gm debt（gpcw 年报，PIT：次年 4/30 可用）

■ 三件事
  health()    体检：覆盖率、缺失率、异常率、退化（std≈0）、负值/零值
  evaluate()  评测：5/10/20 日前向收益的 Rank IC、ICIR、t 值、Q5-Q1 分位差、单调性
  purify()    净化：剔除退化/低覆盖/低 IC；相关性 >0.9 去冗余；给 winsorize 边界与方向
  产物：logs/cache/factor_registry.json + config/factor_rules.yaml + 报告 md

■ 用法
  python -X utf8 -m data.factor_audit --health --json
  python -X utf8 -m data.factor_audit --evaluate --json
  python -X utf8 -m data.factor_audit --purify --json
  python -X utf8 -m data.factor_audit --report --out docs/因子体检报告_20261206.md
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

CACHE = BASE / "logs" / "cache"
REGISTRY = CACHE / "factor_registry.json"
RULES = BASE / "config" / "factor_rules.yaml"
FACTORS = ["mom5", "mom20", "mom60", "vol20", "vol60", "boll_z",
           "pe", "pb", "mcap", "roe", "growth", "revGrowth", "gm", "debt"]


def _panel(codes: List[str], days: int = 500, step: int = 5) -> Tuple[np.ndarray, Dict[str, np.ndarray], List[str]]:
    """构建因子面板：以 HS300 交易日为轴，每只股票按自身序列对齐；缺失=nan。"""
    from data import sf_backtest as SF
    from data import gpcw as G
    idx = SF.load_day("000300")
    if not idx:
        return np.array([]), {}, []
    cal = [int(x) for x in idx["dates"]][-days:]
    ps = [p for p in G.periods() if p.endswith("1231")][-10:]
    annual = {p: G.read_period(p) for p in ps}
    avail = {p: f"{int(p[:4]) + 1}-04-30" for p in ps}
    data = {}
    for c in codes:
        v = SF.load_day(c)
        if v and len(v["close"]) > 80:
            data[c] = v
    codes = list(data)
    if not codes:
        return np.array([]), {}, []
    di = {c: {int(d): i for i, d in enumerate(data[c]["dates"])} for c in codes}
    use_dates = cal[::step]
    frames = []
    for d in use_dates:
        dstr = f"{d // 10000:04d}-{d % 10000 // 100:02d}-{d % 100:02d}"
        use_y = None
        for p, av in avail.items():
            if av <= dstr:
                use_y = p
        fin = annual.get(use_y) or {}
        row = {}
        for c in codes:
            i = di[c].get(d)
            if i is None or i < 61:
                continue
            v = data[c]
            cl = v["close"]
            if cl[i] <= 0:
                continue
            rets = np.diff(cl[i - 60:i + 1]) / cl[i - 60:i]
            f = {"mom5": (cl[i] / cl[i - 5] - 1) * 100 if cl[i - 5] > 0 else None,
                 "mom20": (cl[i] / cl[i - 20] - 1) * 100 if cl[i - 20] > 0 else None,
                 "mom60": (cl[i] / cl[i - 60] - 1) * 100 if cl[i - 60] > 0 else None,
                 "vol20": float(np.std(rets[-20:]) * 100),
                 "vol60": float(np.std(rets[-60:]) * 100),
                 "boll_z": None, "pe": None, "pb": None, "mcap": None,
                 "roe": None, "growth": None, "revGrowth": None, "gm": None, "debt": None}
            ma20 = float(np.mean(cl[i - 19:i + 1]))
            sd20 = float(np.std(cl[i - 19:i + 1]))
            f["boll_z"] = (ma20 - cl[i]) / sd20 if sd20 > 0 else None
            q = fin.get(c) or {}
            if q.get("bps") and q["bps"] > 0:
                f["pb"] = cl[i] / q["bps"]
            if q.get("eps") and q["eps"] > 0:
                f["pe"] = cl[i] / q["eps"]
            if q.get("shares"):
                f["mcap"] = cl[i] * q["shares"]
            if q.get("roe") is not None:
                f["roe"] = q["roe"]
            if q.get("gross_margin") is not None:
                f["gm"] = q["gross_margin"]
            if q.get("debt_ratio") is not None:
                f["debt"] = q["debt_ratio"]
            ys = sorted([p2 for p2 in ps if p2 in annual and c in annual[p2] and avail[p2] <= dstr])
            if len(ys) >= 2:
                cur, prev = annual[ys[-1]][c], annual[ys[-2]][c]
                if cur.get("eps") and prev.get("eps") and prev["eps"] > 0:
                    f["growth"] = (cur["eps"] / prev["eps"] - 1) * 100
                if cur.get("revenue") and prev.get("revenue") and prev["revenue"] > 0:
                    f["revGrowth"] = (cur["revenue"] / prev["revenue"] - 1) * 100
            row[c] = f
        frames.append((d, row))
    if not frames:
        return np.array([]), {}, []
    out_dates = np.array([d for d, _ in frames])
    n_d, n_c = len(frames), len(codes)
    mat = {f: np.full((n_d, n_c), np.nan) for f in FACTORS}
    fwd = {h: np.full((n_d, n_c), np.nan) for h in (5, 10, 20)}
    for ti, (d, row) in enumerate(frames):
        for cj, c in enumerate(codes):
            f = row.get(c)
            if f:
                for k in FACTORS:
                    v = f.get(k)
                    if v is not None and math.isfinite(v):
                        mat[k][ti, cj] = v
            i = di[c].get(d)
            if i is None:
                continue
            v = data[c]
            for h in (5, 10, 20):
                if i + h < len(v["close"]) and v["close"][i] > 0:
                    fwd[h][ti, cj] = v["close"][i + h] / v["close"][i] - 1
    return out_dates, {**mat, **{f"fwd{h}": fwd[h] for h in (5, 10, 20)}}, codes


def _rank(x: np.ndarray) -> np.ndarray:
    return np.argsort(np.argsort(x)).astype(float)


def _ic(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 30:
        return None
    ra, rb = _rank(a[m]), _rank(b[m])
    sa, sb = ra.std(), rb.std()
    if sa <= 0 or sb <= 0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])


def health(codes: Optional[List[str]] = None, days: int = 400) -> Dict[str, Any]:
    if not codes:
        codes = _codes(600)
    _, mat, _ = _panel(codes, days)
    out = {}
    for f in FACTORS:
        x = mat.get(f)
        if x is None or x.size == 0:
            out[f] = {"status": "no-data"}
            continue
        v = x[np.isfinite(x)]
        n = x.size
        cov = len(v) / max(1, n)
        out[f] = {"coverage": round(cov, 3), "n": int(len(v)),
                  "missRate": round(1 - cov, 3),
                  "mean": round(float(v.mean()), 3) if len(v) else None,
                  "std": round(float(v.std()), 3) if len(v) else None,
                  "min": round(float(v.min()), 3) if len(v) else None,
                  "max": round(float(v.max()), 3) if len(v) else None,
                  "zeros": int((v == 0).sum()),
                  "negatives": int((v < 0).sum()),
                  "outliers5z": int((np.abs((v - v.mean()) / (v.std() + 1e-12)) > 5).sum()) if len(v) else 0,
                  "degenerate": bool(len(v) and v.std() < 1e-9),
                  "status": "ok" if cov >= 0.3 and len(v) and v.std() > 1e-9 else "suspect"}
    return {"ok": True, "codes": len(codes), "days": days, "factors": out}


def evaluate(codes: Optional[List[str]] = None, days: int = 500, horizons: Tuple[int, ...] = (5, 10, 20)) -> Dict[str, Any]:
    if not codes:
        codes = _codes(600)
    dates, mat, used = _panel(codes, days)
    if len(dates) == 0:
        return {"ok": False, "error": "面板为空"}
    res: Dict[str, Dict[str, Any]] = {}
    for f in FACTORS:
        x = mat.get(f)
        if x is None:
            continue
        rows: Dict[str, Any] = {}
        for h in horizons:
            y = mat.get(f"fwd{h}")
            ics = []
            for ti in range(len(dates)):
                ic = _ic(x[ti], y[ti])
                if ic is not None:
                    ics.append(ic)
            if not ics:
                rows[f"h{h}"] = None
                continue
            arr = np.asarray(ics)
            mean, sd = float(arr.mean()), float(arr.std())
            t = mean / (sd / math.sqrt(len(arr))) if sd > 0 else 0.0
            # 分位差
            spreads = []
            for ti in range(len(dates)):
                xx, yy = x[ti], y[ti]
                m = np.isfinite(xx) & np.isfinite(yy)
                if m.sum() < 50:
                    continue
                v, r = xx[m], yy[m]
                q = np.argsort(v)
                k = max(1, len(q) // 5)
                spreads.append(float(r[q[-k:]].mean() - r[q[:k]].mean()) * 100)
            rows[f"h{h}"] = {"ic": round(mean, 4), "icStd": round(sd, 4),
                             "icir": round(mean / sd, 3) if sd > 0 else None,
                             "t": round(t, 2), "periods": len(arr),
                             "spreadPct": round(float(np.mean(spreads)), 3) if spreads else None}
        res[f] = rows
    return {"ok": True, "codes": len(used), "dates": len(dates),
            "window": f"{int(dates[0])}-{int(dates[-1])}", "factors": res}


def _codes(limit: int = 600) -> List[str]:
    try:
        from data import strategies as S
        return [str(r.get("code"))[-6:] for r in S.snapshot()][:limit]
    except Exception:
        from data import datastore as DS
        files = sorted((BASE / "logs" / "cache" / "bars").glob("*.json"))
        return [f.stem for f in files[:limit]]


def purify(codes: Optional[List[str]] = None, days: int = 500) -> Dict[str, Any]:
    ev = evaluate(codes, days)
    if not ev.get("ok"):
        return ev
    he = health(codes, min(days, 400))
    scores = {}
    for f, rows in ev["factors"].items():
        r5 = rows.get("h5") or {}
        scores[f] = {"ic5": r5.get("ic"), "icir": r5.get("icir"), "t": r5.get("t"),
                     "spread": r5.get("spreadPct"),
                     "coverage": (he["factors"].get(f) or {}).get("coverage"),
                     "degenerate": (he["factors"].get(f) or {}).get("degenerate")}

    # 截面相关性（每日因子 rank 相关，再取均值）
    corr_pair: Dict[str, float] = {}
    try:
        dates, mat, _ = _panel(codes or _codes(400), days)
        names = [f for f in FACTORS if mat.get(f) is not None]
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = mat[names[i]], mat[names[j]]
                cs = []
                for ti in range(len(dates)):
                    m = np.isfinite(a[ti]) & np.isfinite(b[ti])
                    if m.sum() < 30:
                        continue
                    ra, rb = _rank(a[ti][m]), _rank(b[ti][m])
                    if ra.std() > 0 and rb.std() > 0:
                        cs.append(float(np.corrcoef(ra, rb)[0, 1]))
                if cs:
                    corr_pair[f"{names[i]}|{names[j]}"] = float(np.mean(cs))
    except Exception:
        pass

    keep, drop = {}, {}
    for f, s in scores.items():
        reasons = []
        if s["degenerate"]:
            reasons.append("degenerate")
        if (s["coverage"] or 0) < 0.3:
            reasons.append("low-coverage")
        if s["ic5"] is None:
            reasons.append("no-ic")
        elif abs(s["ic5"]) < 0.005:
            reasons.append(f"weak-ic(|IC5|={abs(s['ic5']):.4f}<0.005)")
        if reasons:
            drop[f] = {"reasons": reasons, **s}
        else:
            keep[f] = {**s, "direction": 1 if (s["ic5"] or 0) >= 0 else -1}
    # 去冗余：|corr|>0.9 且两者都在 keep，保留 |IC5| 大者
    for pair, c in corr_pair.items():
        if abs(c) <= 0.9:
            continue
        a, b = pair.split("|")
        if a in keep and b in keep:
            loser, winner = (a, b) if abs(keep[a]["ic5"] or 0) < abs(keep[b]["ic5"] or 0) else (b, a)
            drop[loser] = {"reasons": [f"redundant-with:{winner}(corr={c:.2f})"], **keep[loser]}
            keep.pop(loser, None)
    registry = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "window": ev.get("window"),
                "codes": ev.get("codes"), "keep": keep, "drop": drop,
                "corrPairs": {k: round(v, 3) for k, v in corr_pair.items() if abs(v) > 0.6},
                "evaluate": ev["factors"], "health": he["factors"]}
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 因子规则（data/factor_audit.py 自动生成）", "version: 1",
             f"updated: \"{registry['updated']}\"", "winsorize: [1, 99]", "factors:"]
    for f, s in keep.items():
        lines.append(f"  {f}: {{direction: {s['direction']}, ic5: {s['ic5']}, coverage: {s['coverage']}}}")
    for f, s in drop.items():
        lines.append(f"  # drop {f}: {','.join(s['reasons'])}")
    RULES.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "keep": list(keep), "drop": list(drop), "registry": str(REGISTRY),
            "rules": str(RULES), "corrHigh": {k: round(v, 2) for k, v in corr_pair.items() if abs(v) > 0.9}}


def report(path: str = "") -> Dict[str, Any]:
    reg = json.loads(REGISTRY.read_text(encoding="utf-8")) if REGISTRY.exists() else {}
    if not reg:
        return {"ok": False, "error": "先跑 --purify"}
    L = ["# 因子体检与净化报告", "", f"窗口：{reg.get('window')}｜样本：{reg.get('codes')} 只",
         f"生成：{reg.get('updated')}", "", "## 保持（keep）", "",
         "| 因子 | IC(5d) | ICIR | t | Q5-Q1% | 覆盖率 | 方向 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for f, s in reg.get("keep", {}).items():
        L.append(f"| {f} | {s.get('ic5')} | {s.get('icir')} | {s.get('t')} | {s.get('spread')} | {s.get('coverage')} | {s.get('direction')} |")
    L += ["", "## 剔除（drop）", ""]
    for f, s in reg.get("drop", {}).items():
        L.append(f"- `{f}`：{', '.join(s.get('reasons') or [])}（IC5={s.get('ic5')}, cov={s.get('coverage')}）")
    L += ["", "## 说明", "",
          "- IC = 截面 Rank IC（每日），ICIR = mean/std，t = ICIR×sqrt(期数)",
          "- 剔除条件：退化 / 覆盖<30% / |IC5|<0.005 / 相关性>0.9 去冗余",
          "- 这些都是「相对排名能力」的体检，不代表可交易 alpha（见严格回测结论）"]
    md = "\n".join(L) + "\n"
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = BASE / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
        return {"ok": True, "path": str(p), "keep": len(reg.get("keep", {})), "drop": len(reg.get("drop", {}))}
    return {"ok": True, "md": md}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="因子体检/评测/净化")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--codes", type=int, default=600)
    ap.add_argument("--days", type=int, default=500)
    ap.add_argument("--health", action="store_true")
    ap.add_argument("--evaluate", action="store_true")
    ap.add_argument("--purify", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    codes = _codes(a.codes)
    if a.health:
        out = health(codes, min(a.days, 400))
    elif a.evaluate:
        out = evaluate(codes, a.days)
    elif a.purify:
        out = purify(codes, a.days)
    else:
        out = report(a.out) if a.out else report()
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

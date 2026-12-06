# -*- coding: utf-8 -*-
r"""data/select_unified.py — 多端选股统一层（DSH / 通达信 / 东财 / 同花顺）

■ 为什么
  本机四套选股各跑各的：DSH 策略、通达信条件选股+策略选股、东财条件筛选、同花顺远航版策略。
  重复度高、口径不一、没人汇总。本模块把它们收进一个「候选池 + 多源投票」层。

■ 怎么做
  1) 采集各源候选（10 个 DSH 策略、7 个 TQ 板块、东财最新命中、同花顺板块池）
  2) 每个源给一个权重（质量类 > 动量类 > 筛选类，理由见 docs）
  3) 统一打分：源权重和 + L2b 稳定加分 - 估值异常扣分
  4) ≥2 个源命中才进最终名单（避免单源噪声），写板块 `DSH精选` + 报告

■ 诚实边界
  回测（2016–2026，无幸存者偏差）已证明这类选股**无稳健 alpha**；本层只做「降噪 + 汇总 + 可读」，
  不承诺收益。权重是人为设定，不是拟合出来的。

■ 用法
  python -X utf8 -m data.select_unified --json
  python -X utf8 -m data.select_unified --write-block --out logs/select_unified.md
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

# 源权重（人为设定并注明理由：质量类给高权重，动量/筛选类给低权重）
DSH_STRATS = {
    # ★R778：权重按 R777 归因结果调整（mf_quality 超额+0.116 最高；multifactor −0.483 最低→降到 0.1）
    "mf_quality": 1.3,
    "combo_qy": 1.0,
    "combo_qq": 0.9,
    "combo_nomom": 1.1,
    "combo_regime": 0.9,
    "value_quality": 1.2,
    "small_cap": 0.8,
    "index_enhance": 0.8,
    "multifactor": 0.1,
    "bollinger": 0.6,
    "combo_nomom": 1.0,
    "combo_regime": 1.0,
    "three_engine": 0.9,
    "quality_small": 1.1,
    "high_div_growth": 1.1,
}
TQ_BLOCKS = {
    "DSH质量价值": 1.2,
    "DSH质量小盘": 1.1,
    "DSH高息低估成长": 1.1,
    "DSH动量多因子": 0.7,
    "DSH布林回归": 0.6,
    "DSH三引擎": 0.9,
    "DSH策略选股": 0.9,
}
BLOCK = "DSH精选"
TOP = 20


def _l2b() -> Dict[str, Any]:
    try:
        from data import roe_stability as RS
        return RS._cache_load()
    except Exception:
        return {}


def _stable(cache: Dict[str, Any], code: str) -> Optional[bool]:
    s = cache.get(str(code)[-6:])
    if not s:
        return None
    cv = s.get("cv")
    return s.get("mean", 0) >= 8 and s.get("min", 0) >= 0 and (cv is None or cv <= 0.25)


def _auto_weights() -> Dict[str, float]:
    try:
        import json as _j
        from datetime import datetime as _dt
        f = BASE / "logs" / "cache" / "source_weights.json"
        d = _j.loads(f.read_text(encoding="utf-8"))
        upd = _dt.strptime(d.get("updated", "")[:10], "%Y-%m-%d")
        if (_dt.now() - upd).days > 45:
            return {}
        return d.get("weights") or {}
    except Exception:
        return {}


def _cfg_weights() -> Dict[str, float]:
    try:
        import yaml as _y
        c = _y.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        return ((c.get("data") or {}).get("select_unified") or {}).get("source_weights") or {}
    except Exception:
        return {}


def collect() -> Dict[str, Dict[str, float]]:
    """{source: {code: weight}}"""
    override = {**_auto_weights(), **_cfg_weights()}
    src: Dict[str, Dict[str, float]] = {}
    # 1) DSH 策略
    try:
        from data import strategies as S
        for name, w in DSH_STRATS.items():
            try:
                r = S.run(name, TOP * 2)
            except Exception:
                continue
            d = {str(p["code"])[-6:]: override.get(name, w) for p in r.get("picks") or []}
            if d:
                src[f"DSH:{name}"] = d
    except Exception:
        pass
    # 2) 通达信 TQ 板块
    try:
        from data import tdx_bridge as TB
        blocks = {b["name"]: b for b in TB.block_list().get("blocks") or []}
        for name, w in TQ_BLOCKS.items():
            b = blocks.get(name)
            if not b:
                continue
            d = {c["code"]: override.get(name, w) for c in b.get("codes") or []}
            if d:
                src[f"TQ:{name}"] = d
    except Exception:
        pass
    # 3) 东财筛选最新命中（15:10 流水线报告）
    try:
        reports = sorted((BASE / "logs").glob("em_tdx_pipeline_*.json"), key=lambda p: p.stat().st_mtime)
        if reports:
            rep = json.loads(reports[-1].read_text(encoding="utf-8"))
            picks = rep.get("picks") or []
            d = {str(p["code"])[-6:]: 0.5 for p in picks}
            if d:
                src["EM:筛选命中"] = d
    except Exception:
        pass
    # 5) qstock 移植：RPS（相对强度）+ 财务打分
    try:
        from data import qstock_factors as QF
        try:
            from data import strategies as S2
            cs2 = [str(r.get("code"))[-6:] for r in S2.snapshot()][:600]
        except Exception:
            cs2 = []
        if cs2:
            rps = QF.rps(cs2)
            if rps.get("ok"):
                strong = [x["code"] for x in rps["top"] if x["rpsScore"] >= 80]
                if strong:
                    src["QS:RPS(>80)"] = {c: 0.6 for c in strong}
            fin = QF.fin_rank(limit=600, top=200)
            if fin.get("ok"):
                good = [r["code"] for r in fin["top"] if r["score"] >= 70]
                if good:
                    src["QS:FIN(>=70)"] = {c: 0.8 for c in good}
    except Exception:
        pass
    # 6) TSP 矩阵策略（tick-stock-panel 移植）：均线金叉 / 回踩 MA20
    try:
        from data import tsp_engine as TE
        try:
            from data import strategies as S3
            cs3 = [str(r.get("code"))[-6:] for r in S3.snapshot()][:400]
        except Exception:
            cs3 = []
        if cs3:
            for sid, label, w in (("ma_golden", "TSP:均线金叉", 0.5), ("pullback_ma20", "TSP:回踩MA20", 0.5)):
                r = TE.scan(sid, 400)
                if r.get("ok") and r.get("items"):
                    src[label] = {x["code"]: w for x in r["items"]}
    except Exception:
        pass
    # 4) 经典形态（myhhub/stock 移植）：停机坪/突破平台/回踩年线/高窄旗/低ATR/海龟
    try:
        from data import classic_scan as CS
        try:
            from data import strategies as S
            cs = [str(r.get("code"))[-6:] for r in S.snapshot()][:800]
        except Exception:
            cs = []
        if cs:
            hits = CS.scan_all_fast(cs)
            for pat, codes in hits.items():
                if codes:
                    src[f"CLASSIC:{pat}"] = {c: 0.5 for c in codes}
    except Exception:
        pass
    return src


def build(top: int = TOP) -> Dict[str, Any]:
    cache = _l2b()
    src = collect()
    scores: Dict[str, float] = {}
    votes: Dict[str, List[str]] = {}
    for name, d in src.items():
        for code, w in d.items():
            scores[code] = scores.get(code, 0.0) + w
            votes.setdefault(code, []).append(name)
    # 质量加分 / 估值扣分
    detail = []
    try:
        from data import strategies as S
        fac = S.factors()
    except Exception:
        fac = {}
    for code in list(scores):
        f = fac.get(code) or {}
        bonus = 0.0
        if _stable(cache, code):
            bonus += 0.4
        pe, pb = f.get("pe"), f.get("pb")
        if isinstance(pe, (int, float)) and pe <= 0:
            bonus -= 0.5
        if isinstance(pb, (int, float)) and pb > 8:
            bonus -= 0.3
        if f.get("tradable") is False:
            bonus -= 1.0
        scores[code] += bonus
        detail.append({
            "code": code, "name": f.get("name") or "",
            "score": round(scores[code], 2), "votes": len(votes[code]),
            "sources": votes[code], "pe": f.get("pe"), "pb": f.get("pb"),
            "bollZ": f.get("boll_z"), "mom20": f.get("mom20"),
            "l2b": _stable(cache, code),
        })
    # 筹码修正：获利比例越高（套牢盘少/浮盈大）→ 抛压大，超额为负（IC=-0.017, t=-2.4）
    try:
        from data import chip_dist as CD
        cand = [d for d in detail if d["votes"] >= 2][:40]
        prs = {}
        for d in cand:
            try:
                r = CD.latest(d["code"])
                if r.get("ok") and r.get("profitRatio") is not None:
                    prs[d["code"]] = float(r["profitRatio"])
            except Exception:
                continue
        if len(prs) >= 10:
            vals = list(prs.values())
            mu = sum(vals) / len(vals)
            sd = (sum((v - mu) ** 2 for v in vals) / len(vals)) ** 0.5 or 1e-9
            for d in detail:
                if d["code"] in prs:
                    z = max(-3, min(3, (prs[d["code"]] - mu) / sd))
                    d["score"] = round(d["score"] - 0.3 * z, 2)
                    d["chipProfit"] = round(prs[d["code"]], 3)
    except Exception:
        pass
    # 至少 2 个源命中，否则只作观察
    final = [d for d in detail if d["votes"] >= 2]
    final.sort(key=lambda d: (-d["score"], -d["votes"]))
    watch = [d for d in detail if d["votes"] == 1]
    watch.sort(key=lambda d: -d["score"])
    out = {
        "ok": True, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "sources": {k: len(v) for k, v in src.items()},
        "sourceCount": len(src),
        "picks": final[:top],
        "watch": watch[:top],
        "note": "多源投票≥2 入精选；权重人为设定；回测无稳健 alpha，仅作研究工具",
    }
    return out


def to_md(d: Dict[str, Any]) -> str:
    L = [f"# 多端选股统一报告 · {d['date']}", ""]
    L.append(f"源数量：{d['sourceCount']}，明细：" + "，".join(f"{k}({v})" for k, v in d["sources"].items()))
    L.append("")
    L.append("## 精选（≥2 源投票）")
    if not d["picks"]:
        L.append("（无）")
    for i, r in enumerate(d["picks"], 1):
        L.append(f"{i}. {r['code']} {r['name']}｜score {r['score']}｜{r['votes']} 源｜"
                 f"PE {r['pe']} PB {r['pb']} 布林z {r['bollZ']} 20日 {r['mom20']}%｜{'L2b✓' if r['l2b'] else 'L2b-'}")
        L.append(f"   来源：{'、'.join(r['sources'])}")
    L.append("")
    L.append("## 观察（单源）")
    for r in d["watch"][:10]:
        L.append(f"- {r['code']} {r['name']}｜{r['sources'][0]}｜PE {r['pe']} PB {r['pb']}")
    L.append("")
    L.append("> 人为权重、非拟合；回测无稳健 alpha，仅作研究工具。")
    return "\n".join(L)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="多端选股统一层")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-block", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    d = build()
    md = to_md(d)
    if a.out:
        p = Path(a.out)
        if not p.is_absolute():
            p = BASE / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
        d["out"] = str(p)
    if a.write_block and d["picks"]:
        try:
            from data import tdx_bridge as TB
            d["block"] = TB.block_write(BLOCK, "replace", [r["code"] for r in d["picks"]])
        except Exception as e:  # noqa: BLE001
            d["block"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(d, ensure_ascii=False) if a.json else md)
    return 0


if __name__ == "__main__":
    sys.exit(main())

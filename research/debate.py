# -*- coding: utf-8 -*-
r"""research/debate.py — 多空辩论与裁决（证据分级 + 未解决分歧）

═══ 为什么（2026-11-30，Vibe-Research 评审 P0-3）═══
Vibe 的「多空辩论」让不同视角围绕**同一份资料**给支持理由/风险/反驳，找出**尚未解决的分歧**；
本模块把纪律写成可测规则：
  · 每条论点必须带 `tier`：`disclosed`（已披露，权重 3）/ `inference`（有依据推断，2）/
    `unverified`（未核实线索，1）/ `refuted`（被反证，0）；
  · 分数 = Σ权重；`bear >= 1.5×bull ⇒ bear`、反之 `bull`，否则 `contested`；
  · 任一方无证据 ⇒ `insufficient`（不硬给结论）；
  · `unresolved` 列出双方未核实/被反证条目，报告必须原样保留。
"""
from __future__ import annotations

WEIGHTS = {"disclosed": 3, "inference": 2, "unverified": 1, "refuted": 0}


def _norm(items, side: str) -> list:
    out = []
    for it in items or ():
        if isinstance(it, str):
            it = {"claim": it, "tier": "unverified"}
        claim = str((it or {}).get("claim") or "").strip()
        if not claim:
            continue
        tier = str(it.get("tier") or "unverified").lower()
        if tier not in WEIGHTS:
            raise ValueError("tier 必须是 %s" % (list(WEIGHTS),))
        out.append({"side": side, "claim": claim, "tier": tier,
                    "evidence": str(it.get("evidence") or "")[:300],
                    "weight": WEIGHTS[tier]})
    return out


def debate(code: str, bull, bear, store=None) -> dict:
    b = _norm(bull, "bull")
    s = _norm(bear, "bear")
    bs = sum(x["weight"] for x in b)
    ss = sum(x["weight"] for x in s)
    unresolved = [x["claim"] for x in b + s if x["tier"] in ("unverified", "refuted")]
    solid = [x for x in b + s if x["tier"] in ("disclosed", "inference")]
    if not b and not s:
        verdict, reason = "insufficient", "双方都没有证据"
    elif bs == 0 and ss == 0 or not solid:
        verdict, reason = "insufficient", "只有未核实/被反证条目"
    elif ss >= bs * 1.5:
        verdict, reason = "bear", "空方证据分 %.0f ≥ 1.5×多方 %.0f" % (ss, bs)
    elif bs >= ss * 1.5:
        verdict, reason = "bull", "多方证据分 %.0f ≥ 1.5×空方 %.0f" % (bs, ss)
    else:
        verdict, reason = "contested", "双方证据接近（%.0f vs %.0f）" % (bs, ss)
    out = {"code": str(code), "verdict": verdict, "reason": reason,
           "bull_score": bs, "bear_score": ss,
           "confidence": round(min(1.0, (bs + ss) / 9.0), 3),
           "unresolved": unresolved,
           "bull": b, "bear": s}
    if store is not None:
        from research import notes as N
        nid = N.create_note(store, "%s 多空辩论" % code, code=code,
                            thesis=verdict, confidence="inference")
        body = "裁决：%s（%s）[C1]" % (verdict, reason)
        N.add_calc(store, nid, "bull_score=%d / bear_score=%d" % (bs, ss),
                   {"bull": bs, "bear": ss}, float(bs - ss), "分")
        N.set_status(store, nid, "complete", body)
        out["note_id"] = nid
    return out

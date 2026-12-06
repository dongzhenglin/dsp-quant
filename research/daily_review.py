# -*- coding: utf-8 -*-
r"""research/daily_review.py — 结构化每日复盘（市场状态/短线情绪/中长线/资金去向）

═══ 为什么（2026-11-30，Vibe-Research 评审 P1-1）═══
Vibe 的「每日复盘」四块固定：市场状态、短线情绪、中长线、资金去向；**每块写自己的数据日**，
取不到的块直接说没取到和原因，**不显示成 0**，标签阈值写死并写在标签上。
本模块只做「结构 + 缺口纪律」，数据由 `provider(date)` 注入（便于换源/测试）：
  · 每块 `status = ok | gap`；缺的键进 `missing`；
  · 输出 `data_date`、`gaps`、markdown；
  · 标签（偏强/活跃等）只在阈值满足时给，并附规则文本。
"""
from __future__ import annotations

REQUIRED = {
    "市场状态": ("up_count", "down_count", "amount_yi"),
    "短线情绪": ("limit_up", "limit_down"),
    "中长线": ("ret5", "ret20"),
    "资金去向": ("inflow_top",),
}


def _block(name: str, raw: dict) -> dict:
    miss = [k for k in REQUIRED[name] if raw.get(k) is None]
    if miss:
        return {"section": name, "status": "gap", "data": {}, "missing": miss,
                "gaps": ["缺少 %s" % ", ".join(miss)]}
    return {"section": name, "status": "ok", "data": {k: raw[k] for k in raw if k != "date"},
            "missing": [], "gaps": []}


def build_review(date: str, provider) -> dict:
    raw = (provider(str(date)) or {})
    if not isinstance(raw, dict):
        raise ValueError("provider 必须返回 dict")
    sections = [_block(n, raw) for n in REQUIRED]
    ok_n = sum(1 for s in sections if s["status"] == "ok")
    labels = []
    try:
        if raw.get("up_count") is not None and raw.get("down_count") is not None:
            ratio = float(raw["up_count"]) / max(1.0, float(raw["up_count"]) + float(raw["down_count"]))
            labels.append("市场宽度 %.0f%%（规则：上涨家数/(上涨+下跌)）" % (ratio * 100))
            if ratio >= 0.6:
                labels.append("偏强（规则：宽度≥60%）")
            elif ratio <= 0.4:
                labels.append("偏弱（规则：宽度≤40%）")
        if raw.get("limit_up") is not None:
            labels.append("涨停 %s 家（规则：涨停数）" % raw["limit_up"])
    except Exception:                                            # noqa: BLE001
        pass
    gaps = [g for s in sections for g in s["gaps"]]
    md = _md(date, sections, labels, gaps)
    return {"date": str(date), "sections": sections, "labels": labels,
            "gaps": gaps, "ok_sections": ok_n, "markdown": md,
            "status": "complete" if ok_n == len(REQUIRED) else "incomplete"}


def _md(date, sections, labels, gaps) -> str:
    lines = ["# 每日复盘 %s" % date, ""]
    if labels:
        lines += ["## 标签", *["- %s" % x for x in labels], ""]
    for s in sections:
        lines.append("## %s（%s）" % (s["section"], s["status"]))
        if s["data"]:
            lines.append("- " + "; ".join("%s=%s" % (k, v) for k, v in list(s["data"].items())[:8]))
        for g in s["gaps"]:
            lines.append("- 〔缺口〕%s" % g)
        lines.append("")
    if gaps:
        lines += ["## 缺口汇总", *["- %s" % g for g in gaps]]
    return "\n".join(lines) + "\n"

# -*- coding: utf-8 -*-
r"""research/deep_dive.py — 个股深挖六阶段（公司画像→财务→盈利预期→估值→风险→报告）

═══ 为什么（2026-11-30，Vibe-Research 评审 P0-2）═══
Vibe 的「个股深挖」固定六阶段，每阶段保留**资料/计算依据/来源冲突/数据缺口**；
缺数据记缺口，不写成 0；无法验证的不写成已完成。
本模块把同一纪律落到 DSH 的本地数据上（provider 可注入，便于测试/换源）：
  · 每阶段 `status = ok | gap`，缺口进 `gaps`；
  · 派生指标（净利率/PE 校验/增速）写成 `calcs`（C#），原始数写成 `evidence`（E#）；
  · 有 note store 时自动建 note + 证据/计算，报告正文带 `[E#]/[C#]`，可被 `verify_report` 检查。
"""
from __future__ import annotations

from typing import Callable

SECTIONS = ("公司画像", "财务", "盈利预期", "估值", "风险", "报告")


def _gap(section: str, why: str) -> dict:
    return {"section": section, "status": "gap", "gaps": [why]}


def run_deep_dive(code: str, provider: Callable[[str], dict], store=None) -> dict:
    """provider(code) -> dict；缺的键就是缺口（不补零、不猜）。"""
    raw = provider(str(code)) or {}
    prof = raw.get("profile") or {}
    fin = raw.get("finance") or {}
    val = raw.get("valuation") or {}
    exp = raw.get("expectations") or {}
    fac = raw.get("factors") or {}
    risks = list(raw.get("risks") or [])
    gaps = list(raw.get("gaps") or [])
    sections = []

    # 1) 公司画像
    if prof.get("name") and prof.get("industry"):
        sections.append({"section": "公司画像", "status": "ok",
                         "data": {"name": prof["name"], "industry": prof["industry"],
                                  "market": prof.get("market", "A")}, "gaps": []})
    else:
        sections.append(_gap("公司画像", "缺少公司名/行业"))

    # 2) 财务
    if fin.get("revenue") and fin.get("net_profit") is not None and fin.get("report_date"):
        d = {"revenue": float(fin["revenue"]), "net_profit": float(fin["net_profit"]),
             "roe": fin.get("roe"), "report_date": str(fin["report_date"])}
        sections.append({"section": "财务", "status": "ok", "data": d, "gaps": []})
    else:
        sections.append(_gap("财务", "缺少营收/净利润/报告期"))

    # 3) 盈利预期
    if exp.get("yoy_revenue") is not None or exp.get("yoy_profit") is not None:
        sections.append({"section": "盈利预期", "status": "ok",
                         "data": {"yoy_revenue": exp.get("yoy_revenue"),
                                  "yoy_profit": exp.get("yoy_profit")}, "gaps": []})
    else:
        sections.append(_gap("盈利预期", "缺少一致预期/同比增速"))

    # 4) 估值（PE 校验：市值/净利润 vs pe_ttm）
    px = val.get("price")
    pe = val.get("pe_ttm")
    mc = val.get("market_cap")
    if px is not None and pe is not None:
        d = {"price": float(px), "pe_ttm": float(pe), "pb": val.get("pb"),
             "market_cap": mc}
        warns = []
        if mc and fin.get("net_profit"):
            pe_calc = float(mc) / float(fin["net_profit"])
            d["pe_calc"] = round(pe_calc, 4)
            if abs(pe_calc - float(pe)) / max(abs(float(pe)), 1e-9) > 0.2:
                warns.append("PE 口径冲突：市值/净利润=%.2f vs pe_ttm=%.2f" % (pe_calc, float(pe)))
        sections.append({"section": "估值", "status": "ok", "data": d, "gaps": warns})
    else:
        sections.append(_gap("估值", "缺少价格/PE"))

    # 5) 风险
    if risks:
        sections.append({"section": "风险", "status": "ok", "data": risks, "gaps": []})
    else:
        sections.append({"section": "风险", "status": "gap", "data": [],
                         "gaps": ["未提供风险条目（不是没有风险）"]})

    # 6) 报告（汇总）
    ok_n = sum(1 for s in sections if s["status"] == "ok")
    sections.append({"section": "报告", "status": "ok" if ok_n >= 4 else "gap",
                     "data": {"sections_ok": ok_n, "sections_total": len(sections)},
                     "gaps": [] if ok_n >= 4 else ["可验证阶段不足 4 个，报告标不完整"]})

    note_id, body = None, ""
    if store is not None:
        con = store
        from research import notes as N
        note_id = N.create_note(con, "%s 个股深挖" % (prof.get("name") or code), code=code,
                                confidence="disclosed" if ok_n >= 5 else "inference")
        ev_ids, parts = {}, []
        if prof:
            ev_ids["profile"] = N.add_evidence(con, note_id, source="本地画像",
                                               quote=str(prof)[:300], asof=str(prof.get("asof", "")))
            parts.append("公司：%s（%s）[%s]" % (prof["name"], prof.get("industry", ""), ev_ids["profile"]))
        if fin:
            ev_ids["fin"] = N.add_evidence(con, note_id, source="财报（%s）" % fin.get("report_date", "?"),
                                           quote="营收 %.4g / 净利润 %.4g" % (float(fin["revenue"]),
                                                                          float(fin["net_profit"])),
                                           asof=str(fin.get("report_date", "")))
            margin = float(fin["net_profit"]) / float(fin["revenue"])
            cid = N.add_calc(con, note_id, "净利率 = 净利润/营收",
                             {"net_profit": fin["net_profit"], "revenue": fin["revenue"]},
                             margin, "")
            parts.append("净利率 %.4f [%s]" % (margin, cid))
        if px is not None and pe is not None:
            ev_ids["val"] = N.add_evidence(con, note_id, source="行情/估值",
                                           quote="price=%s pe_ttm=%s" % (px, pe))
            parts.append("PE(TTM) %s [%s]" % (pe, ev_ids["val"]))
            if mc and fin.get("net_profit"):
                pe_calc = float(mc) / float(fin["net_profit"])
                cid = N.add_calc(con, note_id, "PE(校验) = 市值/净利润",
                                 {"market_cap": mc, "net_profit": fin["net_profit"]}, pe_calc, "倍")
                parts.append("PE(校验) %.2f [%s]" % (pe_calc, cid))
        body = "；".join(parts)
        allg = list(gaps) + [g for s_ in sections for g in s_["gaps"]]
        N.set_status(con, note_id, "complete" if ok_n >= 5 else "incomplete", body)
        if allg:
            con.execute("UPDATE notes SET gaps=? WHERE id=?", ("；".join(allg)[:800], note_id))
            con.commit()

    return {"code": str(code), "sections": sections,
            "gaps": sorted(set(gaps + [g for s in sections for g in s["gaps"]])),
            "note_id": note_id, "body": body,
            "report": _render(code, prof, sections, gaps)}


def _render(code, prof, sections, gaps) -> str:
    lines = ["# %s 个股深挖" % (prof.get("name") or code), ""]
    for s in sections:
        lines.append("## %s（%s）" % (s["section"], s["status"]))
        if s.get("data"):
            lines.append("- " + str(s["data"])[:500])
        for g in s.get("gaps") or []:
            lines.append("- 〔缺口〕%s" % g)
        lines.append("")
    if gaps:
        lines.append("## 全局缺口")
        lines += ["- %s" % g for g in gaps]
    return "\n".join(lines) + "\n"

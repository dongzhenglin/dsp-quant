# -*- coding: utf-8 -*-
r"""tools/research_brief.py — 研究简报（把系统定位成「研究效率工具」的落地）

■ 定位
  不宣称 alpha。输出一张「今天值得看的候选 + 为什么」的清单：
    - 强势板块（5 日排名前 10）
    - 命中东财筛选条件、且属于强势板块的票（与流水线同口径）
    - 质量价值候选（PE/PB 过滤 + L2b 五年 ROE 稳定性）
    - 多策略共识（adaptive）
    - 每只票给出 板块/5日/20日排名、PE/PB、ROE 稳定性

■ 用法
  python -X utf8 tools/research_brief.py --json
  python -X utf8 tools/research_brief.py --out logs/research_brief.md
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import board_perf as BP  # noqa: E402
from data import strategies as S  # noqa: E402


def _fmt_board(b: Dict[str, Any]) -> str:
    parts = [f"今{b.get('day1'):+.2f}%" if b.get("day1") is not None else ""]
    if b.get("d5") is not None:
        parts.append(f"5日{b['d5']:+.2f}%({b.get('rank5')}/{b.get('totalBoards')})")
    if b.get("d20") is not None:
        parts.append(f"20日{b['d20']:+.2f}%({b.get('rank20')}/{b.get('totalBoards')})")
    return " ".join([p for p in parts if p])


def _flow3(code: str) -> Dict[str, Any]:
    """量价资金强度代理：近 3 日成交额/20 日均额、3 日涨幅（真实北向数据当前不可得）。"""
    try:
        from data import board_perf as BP
        rows = BP.read_days(code, 40)
        if len(rows) < 24:
            return {}
        amts = [float(r.get("volume") or 0) for r in rows]
        closes = [float(r.get("close") or 0) for r in rows]
        a3 = sum(amts[-3:]) / 3
        a20 = sum(amts[-20:]) / 20
        ratio = a3 / a20 if a20 > 0 else None
        ret3 = (closes[-1] / closes[-4] - 1) * 100 if len(closes) >= 4 and closes[-4] > 0 else None
        return {"volRatio3": round(ratio, 2) if ratio else None, "ret3": round(ret3, 2) if ret3 is not None else None}
    except Exception:
        return {}


def _ths_members(block: str) -> List[str]:
    try:
        from data import ths_universe as U
        return U.members(block)
    except Exception:
        return []


def build(limit: int = 10, ths_block: str = "") -> Dict[str, Any]:
    rows = S.snapshot()
    fac = S.factors()
    boards = list(dict.fromkeys([str(r.get("board")) for r in rows if r.get("board")]))
    perf = {b["board"]: b for b in BP.boards_overview(rows, boards, 5, [5, 20])}
    strong = [b for b, v in perf.items() if (v.get("rank5") or 999) <= 10]
    try:
        from data import roe_stability as RS
        l2b = RS._cache_load()
    except Exception:
        l2b = {}

    def _stable(code: str) -> bool:
        s = l2b.get(str(code)[-6:])
        if not s:
            return False
        cv = s.get("cv")
        return s.get("mean", 0) >= 8 and s.get("min", 0) >= 0 and (cv is None or cv <= 0.25)


    # 1) 多策略共识
    cons = S.consensus(mode="adaptive", top=max(20, limit * 3))
    # 2) 质量价值（含 L2b）
    vq = S.run("value_quality", limit)
    # 3) 强势板块内、接近布林下轨的票（与流水线口径一致）
    cand = []
    for f in fac.values():
        if not f.get("tradable") or str(f.get("board")) not in strong:
            continue
        if (f.get("boll_z") or 0) <= 0.5:
            continue
        # 质量闸门：正 PE 且不虚高、PB 有上限，过 L2b（有缓存数据时）
        pe, pb = f.get("pe"), f.get("pb")
        if not (isinstance(pe, (int, float)) and 0 < pe <= 100):
            continue
        if not (isinstance(pb, (int, float)) and 0 < pb <= 6):
            continue
        if l2b.get(str(f.get("code"))[-6:]) and not _stable(f.get("code")):
            continue
        cand.append(f)
    cand.sort(key=lambda f: f.get("boll_z") or 0, reverse=True)

    def enrich(code: str, name: str) -> Dict[str, Any]:
        f = fac.get(code) or {}
        b = perf.get(str(f.get("board"))) or {}
        return {"code": code, "name": name, "board": f.get("board"),
                "boardPerf": _fmt_board(b) if b else "",
                "pe": round(f["pe"], 1) if isinstance(f.get("pe"), (int, float)) else None,
                "pb": round(f["pb"], 2) if isinstance(f.get("pb"), (int, float)) else None,
                "bollZ": round(f.get("boll_z") or 0, 2), "mom20": round(f.get("mom20") or 0, 1),
                **_flow3(code), "l2b": _stable(code)}

    mem = set(_ths_members(ths_block)) if ths_block else set()
    if mem:
        cons = [c for c in cons if c["code"] in mem]
        vq = {"picks": [p for p in vq["picks"] if p["code"] in mem], "note": vq.get("note", "")}
        cand = [f for f in cand if f["code"] in mem]
        strong = [b for b in strong if True]
    out = {
        "ok": True, "date": datetime.now().strftime("%Y-%m-%d %H:%M"), "thsBlock": ths_block,
        "thsMembers": len(mem),
        "strongBoards": strong[:12],
        "consensus": [enrich(c["code"], c.get("name")) for c in cons],
        "valueQuality": [enrich(p["code"], p.get("name")) for p in vq["picks"]],
        "strongBoardDips": [enrich(f["code"], f.get("name")) for f in cand[:limit]],
        "note": "研究工具输出：候选与理由，不构成收益承诺",
    }
    return out


def to_md(d: Dict[str, Any]) -> str:
    head = f"# 研究简报 · {d['date']}"
    if d.get("thsBlock"):
        head += f"（股票池：{d['thsBlock']}，{d.get('thsMembers')} 只）"
    L = [head, "",
         f"强势板块（5 日排名前 10）：{('、'.join(d['strongBoards'])) or '无'}", ""]
    for title, key in (("多策略共识", "consensus"), ("质量价值（含 L2b）", "valueQuality"),
                       ("强势板块内布林超跌", "strongBoardDips")):
        L.append(f"## {title}")
        if not d[key]:
            L.append("（无）")
        for i, r in enumerate(d[key], 1):
            flow = ""
            if r.get("volRatio3"):
                flow = f" ｜ 量能×{r['volRatio3']} 3日{r['ret3']:+.1f}%"
            L.append(f"{i}. {r['code']} {r['name']} ｜ {r['board']} {r['boardPerf']} ｜ "
                     f"PE {r['pe']} PB {r['pb']} 布林z {r['bollZ']} 20日 {r['mom20']}%{flow}")
        L.append("")
    L.append("> 研究工具输出，不构成收益承诺；回测显示无稳健 alpha。")
    return "\n".join(L)


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="研究简报")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--ths", default="", metavar="BLOCK")
    a = ap.parse_args(argv)
    d = build(a.limit, a.ths)
    md = to_md(d)
    if a.out:
        p = Path(a.out)
        if not p.is_absolute():
            p = BASE / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
        d["out"] = str(p)
    print(json.dumps(d, ensure_ascii=False) if a.json else md)
    return 0


if __name__ == "__main__":
    sys.exit(main())

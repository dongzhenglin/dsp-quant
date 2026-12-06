# -*- coding: utf-8 -*-
r"""tools/dashboard.py — 单文件 HTML 量化仪表盘（移植 TSP/quant-dashboard 的「纯前端面板」思路，R792）

■ 来源
  https://github.com/wubangxiong/quant-dashboard （纯前端单文件 index.html：实时信号引擎 + AI 事件分析）
  其设计要点：**单文件、无后端、离线可开、面板化（行情/信号/策略/日志/回测）**。
  DSH 版本把这些面板接到真实数据链上，生成一个自包含 HTML 报告。

■ 面板
  1. 头部：日期 / 数据源状态 / 最新流水线摘要
  2. 市场概览：HS300 收盘与涨跌、涨跌家数、强势板块 Top10（5日/20日排名）
  3. 信号面板：TSP 8 策略命中数 + 监控规则命中
  4. 多源精选：select_unified Top10（票数/筹码获利比例）
  5. 研究简报：research_brief 文本（本地规则，非 AI）
  6. 回测：TSP 策略回测统计（PF/胜率/累计/回撤）
  7. 纸面净值：paper_track 累计净值曲线（内联 SVG）
  8. 源归因：最新流水线 attribution 结果

■ 用法
  python -X utf8 tools/dashboard.py --out logs/dashboard.html
  python -X utf8 tools/dashboard.py --out logs/dashboard.html --quick   # 跳过简报/精选
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _esc(x: Any) -> str:
    return html.escape(str(x)) if x is not None else ""


def _table(headers: List[str], rows: List[List[Any]], cls: str = "") -> str:
    th = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    trs = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f'<table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>'


def _latest_pipeline() -> Dict[str, Any]:
    try:
        p = sorted((BASE / "logs").glob("em_tdx_pipeline_*.json"), key=lambda x: x.stat().st_mtime)[-1]
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _market() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        from data import sf_backtest as SF
        v = SF.load_day("000300")
        if v:
            out["index"] = {"close": round(float(v["close"][-1]), 2),
                            "pct": round(float(v["close"][-1] / v["close"][-2] - 1) * 100, 2) if len(v["close"]) > 1 else None,
                            "date": int(v["dates"][-1])}
    except Exception:
        pass
    try:
        from data import strategies as S
        rows = S.snapshot()
        up = sum(1 for r in rows if (r.get("changePct") or 0) > 0)
        down = sum(1 for r in rows if (r.get("changePct") or 0) < 0)
        out["breadth"] = {"up": up, "down": down, "total": len(rows)}
        boards = [str(r.get("board")) for r in rows if r.get("board")]
        from data import board_perf as BP
        perf = BP.boards_overview(rows, list(dict.fromkeys(boards)), 5, [5, 20])
        items = perf if isinstance(perf, list) else [{"board": k, **v} for k, v in perf.items()]
        items = [x for x in items if x.get("rank5")]
        items.sort(key=lambda x: x.get("rank5") or 999)
        out["boards"] = [{"board": x.get("board"), "d5": x.get("d5"), "d20": x.get("d20"),
                          "rank5": x.get("rank5")} for x in items[:10]]
    except Exception:
        pass
    return out


def _tsp() -> Dict[str, Any]:
    out = {}
    try:
        from data import tsp_engine as T
        for sid in ("ma_golden", "pullback_ma20"):
            r = T.scan(sid, 300)
            out[sid] = {"name": T.STRATEGIES[sid]["name"], "hits": r.get("hits"),
                        "codes": [x["code"] for x in r.get("items", [])][:5]}
    except Exception:
        pass
    try:
        from data import monitor_rules as M
        r = M.evaluate(300)
        out["rules"] = r.get("hits")
    except Exception:
        pass
    return out


def _unified(limit: int = 10) -> List[Dict[str, Any]]:
    try:
        from data import select_unified as SU
        d = SU.build()
        return d.get("picks", [])[:limit]
    except Exception:
        return []


def _brief() -> str:
    try:
        import importlib.util as IU
        spec = IU.spec_from_file_location("rb", str(BASE / "tools" / "research_brief.py"))
        RB = IU.module_from_spec(spec)
        spec.loader.exec_module(RB)
        d = RB.build(5)
        return RB.to_md(d)
    except Exception:
        return "（简报生成失败）"


def _backtests() -> List[Dict[str, Any]]:
    rows = []
    try:
        from data import tsp_engine as T
        for sid in ("ma_golden", "pullback_ma20"):
            r = T.backtest(sid, 120)
            rows.append(r)
    except Exception:
        pass
    return rows


def _paper() -> Dict[str, Any]:
    try:
        import json as j
        return j.loads((BASE / "logs" / "paper_track.json").read_text(encoding="utf-8"))
    except Exception:
        return {"periods": [], "nav": 1.0}


def _svg(nav: List[float], w: int = 560, h: int = 120) -> str:
    if len(nav) < 2:
        return '<div class="muted">暂无纸面净值（T+5 结算后出现）</div>'
    lo, hi = min(nav), max(nav)
    rng = (hi - lo) or 1e-9
    pts = []
    for i, v in enumerate(nav):
        x = 10 + i * (w - 20) / (len(nav) - 1)
        y = h - 10 - (v - lo) / rng * (h - 20)
        pts.append(f"{x:.1f},{y:.1f}")
    return (f'<svg viewBox="0 0 {w} {h}" class="chart"><polyline fill="none" stroke="#39d2c0" '
            f'stroke-width="2" points="{" ".join(pts)}"/></svg>')


def _attr(rep: Dict[str, Any]) -> List[List[Any]]:
    a = ((rep.get("steps") or {}).get("attribution") or {})
    src = (a.get("top") or []) + (a.get("bottom") or [])
    if not src:
        try:
            from data import ledger_ops as LO
            rk = LO.ranking()
            src = [{"source": r["source"], "avgExcess": r.get("avgExcess"),
                    "hitRate": r.get("hitRate"), "periods": r.get("periods")}
                   for r in (rk.get("hist") or [])[:8]]
        except Exception:
            src = []
    rows = []
    for r in src:
        name = str(r.get("source", "")).replace("HIST:", "")
        rows.append([name, r.get("avgExcess"), r.get("hitRate"), r.get("periods")])
    return rows


CSS = """
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--text:#c9d1d9;--muted:#8b949e;--red:#f85149;--green:#3fb950;--cyan:#39d2c0;--gold:#d2991d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:'Microsoft YaHei',system-ui,sans-serif;font-size:13px}
header{padding:16px 20px;border-bottom:1px solid var(--line);display:flex;gap:24px;align-items:baseline;flex-wrap:wrap}
h1{font-size:18px;margin:0}h2{font-size:14px;margin:0 0 8px;color:var(--cyan)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:1px;background:var(--line)}
.panel{background:var(--panel);padding:14px 16px;min-height:120px}
table{width:100%;border-collapse:collapse;font-size:12px}th{color:var(--muted);text-align:left;font-weight:500;border-bottom:1px solid var(--line);padding:4px 6px}
td{padding:4px 6px;border-bottom:1px solid rgba(48,54,61,.4)}
.red{color:var(--red)}.green{color:var(--green)}.gold{color:var(--gold)}.muted{color:var(--muted)}
pre{white-space:pre-wrap;font-size:12px;color:var(--text);background:#0b0f14;padding:10px;border-radius:6px;max-height:320px;overflow:auto}
.chart{width:100%;height:120px;background:#0b0f14;border-radius:6px}
.kv{display:flex;gap:18px;flex-wrap:wrap}.kv div{background:#0b0f14;padding:8px 12px;border-radius:6px}
"""


def build(quick: bool = False) -> str:
    rep = _latest_pipeline()
    mk = _market()
    tsp = _tsp()
    picks = [] if quick else _unified(10)
    brief = "" if quick else _brief()
    bts = _backtests() if not quick else []
    paper = _paper()
    idx = mk.get("index") or {}
    breadth = mk.get("breadth") or {}
    parts: List[str] = []
    parts.append(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>DSHQuant 仪表盘</title>
<style>{CSS}</style></head><body>
<header><h1>DSHQuant 量化仪表盘</h1>
<span class="muted">生成 {_esc(datetime.now().strftime('%Y-%m-%d %H:%M'))}</span>
<span>HS300 <b class="{'red' if (idx.get('pct') or 0) >= 0 else 'green'}">{_esc(idx.get('close'))} {_esc(idx.get('pct'))}%</b></span>
<span>涨/跌 <b class="red">{_esc(breadth.get('up'))}</b>/<b class="green">{_esc(breadth.get('down'))}</b>（{_esc(breadth.get('total'))}）</span>
<span class="muted">流水线：{_esc(rep.get('started') or '无')}</span></header><div class="grid">""")

    # 1 强势板块
    rows = [[b["board"], b.get("d5"), b.get("d20"), b.get("rank5")] for b in (mk.get("boards") or [])]
    parts.append(f'<div class="panel"><h2>强势板块 Top10（5日）</h2>{_table(["板块","5日%","20日%","5日排名"], rows)}</div>')

    # 2 TSP 信号
    rows = [[v["name"], v["hits"], "、".join(v["codes"])] for k, v in tsp.items() if k != "rules"]
    parts.append(f'<div class="panel"><h2>TSP 信号引擎</h2>{_table(["策略","命中","样例"], rows)}'
                 f'<div class="muted" style="margin-top:8px">监控规则命中：{_esc(tsp.get("rules"))}</div></div>')

    # 3 多源精选
    rows = [[p.get("code"), p.get("name"), p.get("votes"), p.get("score"), p.get("chipProfit"),
             "✓" if p.get("l2b") else ""] for p in picks]
    parts.append(f'<div class="panel"><h2>多源精选（≥2 源）</h2>{_table(["代码","名称","源数","得分","获利比例","L2b"], rows)}</div>')

    # 4 回测
    rows = [[b.get("name"), b.get("periods"), b.get("profitFactor"), b.get("hitRate"),
             b.get("cumRet"), b.get("maxDD")] for b in bts]
    parts.append(f'<div class="panel"><h2>TSP 策略回测（信号级）</h2>'
                 f'{_table(["策略","期数","PF","胜率%","累计%","回撤%"], rows)}'
                 f'<div class="muted" style="margin-top:6px">口径：信号日等权、T+1开盘、持有到出场或20日、扣费；非组合净值</div></div>')

    # 5 纸面净值
    nav = [1.0]
    try:
        nav += [1.0 + sum(p["ret"] for p in paper.get("periods", [])[:i + 1]) for i in range(len(paper.get("periods", [])))]
    except Exception:
        pass
    parts.append(f'<div class="panel"><h2>纸面净值（DSH精选）</h2>{_svg(nav)}'
                 f'<div class="kv" style="margin-top:8px"><div>期数 <b>{_esc(len(paper.get("periods") or []))}</b></div>'
                 f'<div>净值 <b>{_esc(paper.get("nav"))}</b></div></div></div>')

    # 6 源归因
    parts.append(f'<div class="panel"><h2>源归因（5日超额）</h2>{_table(["源","超额%","胜率%","期数"], _attr(rep))}</div>')

    # 7 研究简报
    if brief:
        parts.append(f'<div class="panel" style="grid-column:1/-1"><h2>研究简报（本地规则生成）</h2>'
                     f'<pre>{_esc(brief)}</pre></div>')

    parts.append('</div><footer style="padding:12px 20px;color:#8b949e">DSHQuant · 单文件离线仪表盘 · 数据来自本地仓/多源 · 非投资建议</footer></body></html>')
    return "".join(parts)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="生成单文件量化仪表盘")
    ap.add_argument("--out", default=str(BASE / "logs" / "dashboard.html"))
    ap.add_argument("--quick", action="store_true", help="跳过简报/精选（更快）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    html_doc = build(a.quick)
    p = Path(a.out)
    if not p.is_absolute():
        p = BASE / p
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(html_doc, encoding="utf-8")
    out = {"ok": True, "path": str(p), "bytes": len(html_doc.encode("utf-8")),
           "sections": html_doc.count("<div class=\"panel")}
    print(json.dumps(out, ensure_ascii=False) if a.json else out["path"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

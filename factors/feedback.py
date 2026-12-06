# -*- coding: utf-8 -*-
r"""factors/feedback.py — 从"一次运行的证据 + 经验记忆"生成**下一轮研究计划** ★R712

## 为什么要这一层（对标 QuantMind / RD-Agent 的什么）

RD-Agent 的循环是 `hypothesis_gen → experiment → runner → **summarizer（feedback）** → 下一轮`
（`alphaagent/app/qlib_rd_loop/conf.py`）。QuantMind 侧对应 `research_pipeline.py`（33 KB）+
`factor_pool_evidence.py` / `factor_pool_memory.py`。

本仓 `pipeline.render_md` 已经把**一次运行**的淘汰原因、门槛、对照组写得很细，但它是**当轮快照**：
- 没有回答"下一轮该改什么"（换方向？换词表？收紧门槛？）；
- 没有把当轮结论**变成下一轮的输入**（只留在归档里）。

本模块做两件事（都**只读**，不自动改配置、不改打分口径）：
1. `plan()`：把一份归档 + 记忆汇总成结构化"下一轮计划"（含证据计数与建议动作）；
2. `render_md()`：人读版；`agenda_patch` 给出**建议的**议程改动（YAML 片段，需人工确认后写入）。

★ 铁律：本模块**不**自动暂停方向、**不**自动改门槛——建议与执行分开，避免"一次噪声运行把方向判死"。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["load_archive", "reject_histogram", "plan", "render_md", "SUGGESTIONS"]

#: 淘汰原因 → 建议动作（模板；`{}` 由证据填充）
SUGGESTIONS = {
    "low_coverage": ("换叶子/预处理", "覆盖率是硬门槛：先看 culprit_leaves 是哪些叶子在窗口内稀疏，"
                                   "换成语义相近但覆盖更好的叶子（或用 RANK/ZSCORE 包装救稀疏）"),
    "icir": ("换机制/换持有期", "ICIR 未过 = 该公式在这个持有期上没有截面预测力；"
                               "换机制（不是换算子排列），或换 ic_horizon 后重测"),
    "dedup": ("换赛道", "与池内锚点相关过高 = 同构，没有增量；本方向大概率已被覆盖，"
                        "换方向或加正交约束"),
    "degenerate": ("避开稀疏/并列因子", "截面上并列太多（tie_ratio>3）⇒ TopN 退化成按代码序；"
                                       "避免事件型 0/1 叶子直接排序"),
    "no_ic": ("查数据/样本", "有效 IC 样本不足：先看评估窗口与覆盖，别急着换公式"),
    "year_flip": ("查 regime", "分年 ICIR 翻转 = 只在某一年有效；要么限定适用域，要么放弃"),
    "constant": ("换叶子", "求值结果是常量（std≈0）：公式退化了，检查算子嵌套是否把信号抹平"),
    "syntax": ("修文法", "RPN 语法非法：叶子数必须 = Σ(arity−1)+1"),
    "impl": ("修实现", "求值抛异常 = 实现 bug，不是「公式没用」；先修代码"),
}


def load_archive(path: str | Path) -> dict:
    """读工厂归档 JSON（`output/factor_factory/factory_run_*.json`）"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    return json.loads(p.read_text(encoding="utf-8"))


def reject_histogram(rep: dict) -> dict[str, int]:
    """当轮淘汰原因直方图（优先用归档自带的 `stage_a.reject_reasons`）"""
    sa = rep.get("stage_a") or {}
    # ★优先从候选的**闸门结果**推原因（`reject_reasons` 里混着 `ok`=求值成功，不是淘汰原因）
    hist: dict[str, int] = {}
    for c in (sa.get("all_valid") or []):
        if c.get("gate_result", {}).get("pass_stage_a"):
            continue
        why = "icir"
        if not c.get("ok"):
            why = str(c.get("status") or "unknown")
        elif c.get("pass_dedup") is False:
            why = "dedup"
        elif c.get("year_flip"):
            why = "year_flip"
        elif c.get("gate_result", {}).get("degenerate"):
            why = "degenerate"
        hist[why] = hist.get(why, 0) + 1
    if hist:
        return hist
    rr = sa.get("reject_reasons")
    if isinstance(rr, dict):
        return {str(k): int(v) for k, v in rr.items() if str(k) != "ok"}
    return {}


def _dir_yield(rep: dict, records: list[dict]) -> dict[str, dict]:
    """本轮按方向的产出（优先用记忆；记忆为空则退回 rep 的 direction 总览）"""
    run_id = str(rep.get("run_id") or "")
    out: dict[str, dict] = {}
    for r in records or []:
        if run_id and r.get("run_id") != run_id:
            continue
        d = str(r.get("direction") or "") or "(未归属)"
        s = out.setdefault(d, {"stage_a": 0, "stage_a_pass": 0, "stage_b": 0, "stage_b_pass": 0})
        if r.get("stage") == "stage_a":
            s["stage_a"] += 1
            s["stage_a_pass"] += 1 if r.get("verdict") == "pass" else 0
        elif r.get("stage") == "stage_b":
            s["stage_b"] += 1
            s["stage_b_pass"] += 1 if r.get("verdict") == "pass" else 0
    return out


def plan(rep: dict, records: list[dict] | None = None, agenda: dict | None = None) -> dict:
    """生成结构化"下一轮计划"（纯函数：不读盘、不写盘；`records`/`agenda` 由调用方给）"""
    from factors import agenda as _ag
    from factors import memory as _mem

    hist = reject_histogram(rep)
    total_rej = sum(hist.values()) or 1
    ranked = sorted(hist.items(), key=lambda kv: -kv[1])
    sa = rep.get("stage_a") or {}
    sb = rep.get("stage_b") or {}
    n_sb_pass = sum(1 for r in sb.values() if str(r.get("verdict") or "").startswith("✅"))

    fam = _mem.family_stats(records or [], top=8)
    dom = [f for f in fam if f["n"] >= 3]
    dy = _dir_yield(rep, records or [])

    actions: list[dict] = []
    if ranked:
        top_reason, top_n = ranked[0]
        act = SUGGESTIONS.get(top_reason)
        if act and top_n / total_rej >= 0.35:
            actions.append({"priority": 1, "action": act[0], "reason": act[1],
                            "evidence": {"reason": top_reason, "n": top_n,
                                         "share": round(top_n / total_rej, 3)}})
    if sa.get("pass_all") and n_sb_pass == 0:
        actions.append({"priority": 1, "action": "收紧评分口径/换调仓",
                        "reason": "Stage A 有通过但组合层 0 条 ⇒ 截面信号未转化成组合超额（换持有期/加行业中性/降 TopN）",
                        "evidence": {"pass_all": sa.get("pass_all"), "stage_b": len(sb)}})
    if dom:
        actions.append({"priority": 2, "action": "给同族设配额",
                        "reason": "同一族被反复尝试（>=3 次）⇒ 生成器在族内空转，应按 canonical_id 限额",
                        "evidence": [{"readable": f["readable"], "n": f["n"],
                                      "best_icir": f["best_icir"]} for f in dom[:3]]})
    # ★方向层面的暂停/换赛道判据只有一处：`agenda.suggestions()`（跨轮计数）。
    #   本模块**不自建**第二套（否则同一判据两份实现 ⇒ 迟早分叉）。
    ag_sug = []
    if agenda:
        try:
            prog = _ag.progress(agenda, records or [])
            ag_sug = _ag.suggestions(agenda, prog)
        except Exception as e:                                        # noqa: BLE001
            ag_sug = [{"direction": "?", "action": "议程读取失败", "reason": str(e),
                       "evidence": {}}]
    for sg in ag_sug:
        if sg.get("action") in ("paused", "收紧口径"):
            actions.append({"priority": 2,
                            "action": f"议程建议 {sg['direction']}：{sg['action']}",
                            "reason": sg.get("reason"),
                            "evidence": sg.get("evidence")})

    patch: list[str] = []
    for sg in ag_sug:
        if sg.get("action") == "paused":
            patch.append(f"# directions[{sg['direction']}]: status: paused   # 证据：{sg.get('reason')}")
    return {"run_id": rep.get("run_id") or Path(str((rep.get("artifacts") or {}).get("json") or "")).stem,
            "theme": rep.get("theme"), "direction": rep.get("direction"),
            "gate_set": rep.get("gate_set"), "window": rep.get("window"),
            "counts": {"evaluated": sa.get("evaluated"), "valid": sa.get("valid"),
                       "pass_all": sa.get("pass_all"), "stage_b": len(sb),
                       "stage_b_pass": n_sb_pass},
            "reject_histogram": dict(ranked),
            "direction_yield": dy,
            "dominant_families": dom[:3],
            "actions": sorted(actions, key=lambda x: x["priority"]),
            "agenda_patch": patch,
            "note": ("只读建议：不会自动改议程/门槛。确认后再手改 config/factor_agenda.yaml，"
                     "并按 docs/因子工厂_AlphaGPT_20261004.md §4.11 的纪律分轮报告。")}


def render_md(pl: dict) -> str:
    c = pl.get("counts") or {}
    lines = [f"# 下一轮研究计划（run `{pl.get('run_id')}`）", "",
             f"- 主题：{pl.get('theme')}｜方向：{pl.get('direction') or '(未归属)'}",
             f"- 规模：评估 {c.get('evaluated')} / 合法 {c.get('valid')} / "
             f"Stage A 过 {c.get('pass_all')} / Stage B {c.get('stage_b')}（过 {c.get('stage_b_pass')}）",
             f"- 门槛：{json.dumps(pl.get('gate_set') or {}, ensure_ascii=False)[:200]}", "",
             "## 淘汰原因（当轮）", ""]
    hist = pl.get("reject_histogram") or {}
    if hist:
        for k, v in hist.items():
            lines.append(f"- `{k}`：{v} 条")
    else:
        lines.append("- 无淘汰记录（或归档未含）")
    lines += ["", "## 按方向产出", ""]
    dy = pl.get("direction_yield") or {}
    if dy:
        for d, s in sorted(dy.items()):
            lines.append(f"- {d}：stage_a {s['stage_a_pass']}/{s['stage_a']}、"
                         f"stage_b {s['stage_b_pass']}/{s['stage_b']}")
    else:
        lines.append("- 无方向标注（用 `run --direction Dxx` 才会按方向统计）")
    if pl.get("dominant_families"):
        lines += ["", "## 同族霸榜（前 3）", ""]
        for f in pl["dominant_families"]:
            lines.append(f"- {f.get('readable')}：{f['n']} 次（best ICIR {f.get('best_icir')}）")
    lines += ["", "## 下一轮动作（按优先级）", ""]
    if pl.get("actions"):
        for a in pl["actions"]:
            lines.append(f"{a['priority']}. **{a['action']}** —— {a['reason']}")
    else:
        lines.append("- 无突出短板：保持议程，增加同一方向的样本量（或多 seed 对照）")
    if pl.get("agenda_patch"):
        lines += ["", "## 议程改动建议（YAML 片段，需人工确认后写入）", "", "```yaml"]
        lines += pl["agenda_patch"]
        lines += ["```"]
    lines += ["", f"> {pl.get('note')}"]
    return "\n".join(lines) + "\n"

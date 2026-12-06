# -*- coding: utf-8 -*-
r"""factors/memory.py — 因子研究经验记忆（跨轮累积的"试过什么、结果如何"）★R712

## 为什么要这一层（对标 QuantMind / RD-Agent 的什么）

`alphaagent/components/coder/CoSTEER/evolving_strategy.py` 的 `evolve()` 只做三件事，其中两件是
**"不再重复劳动"**：

```python
if task_desc in queried_knowledge.success_task_to_knowledge_dict:   # 成功过 ⇒ 直接复用实现
    evo.sub_workspace_list[i] = ...success_task_to_knowledge_dict[task_desc].implementation
elif task_desc not in queried_knowledge.failed_task_info_set:       # 没失败过 ⇒ 才去做
    to_be_finished_task_index.append(i)
```

QuantMind 侧对应 `experience_memory.py`（15.7 KB）+ `factor_pool_memory.py`（12.7 KB）
+ `trajectory_store.py`（13.7 KB）。

本仓 `factors/factory` 每次运行都会产出**很详细的淘汰原因**（`stage_a.reject_reasons`、
每条候选的 `status/icir/max_abs_corr/degenerate`），但这些证据**跑完就留在归档里**：
下一轮生成器仍然从零采样，**不知道"这个家族上轮已经证伪""这个方向 8 次尝试全灭"**。

本模块把"尝试"变成**可检索的记忆**（append-only JSONL），供三处消费：
1. `factors/agenda.suggestions`：按方向统计产出 → 建议暂停/换赛道；
2. `factors/feedback`：生成下一轮研究计划（人读）；
3. LLM 生成引擎（`generator.build_llm_prompt` 的 forbidden 段）：把"已证伪家族"写回提示词。

## 记录格式（一行一条 JSON；append-only，不覆盖）

```json
{"ts":"2026-11-28 23:10:00","run_id":"factory_run_D01_20261128_231000","run_mode":"full",
 "direction":"D01","stage":"stage_a","verdict":"reject","reason":"dedup",
 "formula":["ret20","lowvol20","SUB"],"readable":"SUB(ret20, lowvol20)",
 "canonical_id":"...","icir":0.31,"t_hac":2.1,"max_abs_corr":0.62,"degenerate":false,"seed":20261128}
```

★ 三条纪律：
1. **append-only**：不改历史（研究日志一旦可回溯修改就不可信）；
2. **幂等**：同 `(run_id, stage, canonical_id)` 重复写入自动跳过（重跑同一轮不会翻倍）；
3. **dry-run 单独标注**（`run_mode: dry`）：`known_bad()` **默认只采信 full 运行** ——
   实验/对照轮不该把家族"判死"。

## 用法

    from factors.memory import records_from_run, append, load, known_bad, summary, prompt_block
    recs = records_from_run(report_dict)      # 从工厂报告转记录
    append(recs)                               # 幂等写入
    bad  = known_bad(direction="D01")         # {'canonical_id', ...} 已证伪
    txt  = prompt_block(direction="D01")      # 给 LLM 的"别再试这些"
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["BASE", "MEM_DIR", "MEM_PATH", "records_from_run", "append", "load", "query",
           "known_bad", "family_stats", "summary", "prompt_block", "stats_by_direction"]

MEM_DIR = BASE / "output" / "factor_memory"
MEM_PATH = MEM_DIR / "experience.jsonl"

#: 计入"已证伪"的 stage_a 淘汰原因（低覆盖/低 ICIR/同构/退化 = 这条公式本身不行）
BAD_REASONS = ("low_coverage", "no_ic", "syntax", "constant", "impl", "icir", "dedup",
               "degenerate", "sparse")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _reason_of(c: dict) -> str:
    """从候选记录推"为什么被淘汰"（与 pipeline._why_not 同口径，但只取**类别**便于统计）"""
    if not c.get("ok"):
        return str(c.get("status") or "unknown")
    if c.get("year_flip"):
        return "year_flip"
    if c.get("pass_icir") is False:
        return "icir"
    if c.get("pass_dedup") is False:
        return "dedup"
    if c.get("degenerate"):
        return "degenerate"
    return "pass"


def records_from_run(rep: dict, run_mode: str = "") -> list[dict]:
    """工厂报告 → 记忆记录（只读转换，不改 rep）

    * `stage_a`：对 `stage_a.all_valid` 每条候选各一条（含淘汰原因）；
    * `stage_b`：对 `stage_b` 里每条（判定 ✅/❌）各一条；
    * `direction`：取 `rep["direction"]`（`run --direction D01` 写入；缺省 = 空 ⇒ 归"(未归属)"）。
    """
    if not isinstance(rep, dict):
        return []
    ts = _now()
    run_id = str(rep.get("run_id") or "").strip()
    if not run_id:
        arts = (rep.get("artifacts") or {}).get("json") or ""
        run_id = Path(arts).stem if arts else f"adhoc_{ts.replace(':', '').replace(' ', '_')}"
    mode = run_mode or ("dry" if rep.get("dry_run") else "full")
    direction = str(rep.get("direction") or "").strip()
    seed = ((rep.get("engine") or {}).get("seed"))
    out: list[dict] = []
    for c in ((rep.get("stage_a") or {}).get("all_valid") or []):
        out.append({
            "ts": ts, "run_id": run_id, "run_mode": mode, "direction": direction,
            "stage": "stage_a",
            "verdict": "pass" if c.get("pass_stage_a") else "reject",
            "reason": _reason_of(c),
            "formula": list(c.get("tokens") or []), "readable": c.get("readable"),
            "canonical_id": c.get("canonical_id"),
            "icir": c.get("icir"), "t_hac": c.get("t_hac"),
            "max_abs_corr": c.get("max_abs_corr"),
            "degenerate": bool(c.get("degenerate")), "seed": seed,
        })
    for key, rec in (rep.get("stage_b") or {}).items():
        v = str(rec.get("verdict") or "")
        out.append({
            "ts": ts, "run_id": run_id, "run_mode": mode, "direction": direction,
            "stage": "stage_b",
            "verdict": "pass" if v.startswith("✅") else "reject",
            "reason": ("stage_b_pass" if v.startswith("✅") else
                       ("stage_b_floor" if "最差年" in v else "stage_b_excess")),
            "formula": list(rec.get("tokens") or []), "readable": rec.get("readable"),
            "canonical_id": rec.get("canonical_id"),
            "icir": rec.get("icir"),
            "max_abs_corr": (rec.get("stage1") or {}).get("max_abs_corr")
            if isinstance(rec.get("stage1"), dict) else rec.get("max_abs_corr"),
            "degenerate": bool(rec.get("degenerate")), "seed": seed,
        })
    return out


def _key(r: dict) -> tuple:
    return (str(r.get("run_id") or ""), str(r.get("stage") or ""),
            str(r.get("canonical_id") or "|".join(r.get("formula") or [])))


def append(records: list[dict], path: str | Path | None = None) -> dict:
    """幂等追加（同 `(run_id, stage, canonical_id)` 跳过）；返回 `{written, skipped, path}`"""
    p = Path(path) if path else MEM_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    existing: set[tuple] = set()
    if p.exists():
        for r in load(path=p):
            existing.add(_key(r))
    written = skipped = 0
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        for r in records or []:
            k = _key(r)
            if k in existing:
                skipped += 1
                continue
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
            existing.add(k)
            written += 1
    return {"written": written, "skipped": skipped, "path": str(p)}


def load(path: str | Path | None = None) -> list[dict]:
    """读全部记录（坏行跳过并计数，不因一行坏 JSON 让整份记忆不可用）"""
    p = Path(path) if path else MEM_PATH
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:                                          # noqa: BLE001
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def query(records: list[dict] | None = None, direction: str | None = None,
          verdict: str | None = None, stage: str | None = None,
          run_mode: str | None = None, limit: int | None = None) -> list[dict]:
    rs = records if records is not None else load()
    out = []
    for r in rs:
        if direction is not None and str(r.get("direction") or "") != str(direction):
            continue
        if verdict is not None and r.get("verdict") != verdict:
            continue
        if stage is not None and r.get("stage") != stage:
            continue
        if run_mode is not None and r.get("run_mode") != run_mode:
            continue
        out.append(r)
    if limit:
        out = out[-int(limit):]
    return out


def known_bad(direction: str | None = None, records: list[dict] | None = None) -> set[str]:
    """已证伪的**公式键**（`canonical_id` 优先，回退 RPN 串）—— 供生成器/提示词跳过

    ★ 只采信 `run_mode == "full"` 的 stage_a 失败（dry/对照轮不判死）。
    """
    rs = records if records is not None else load()
    bad: set[str] = set()
    for r in rs:
        if r.get("run_mode") != "full":
            continue
        if r.get("stage") != "stage_a" or r.get("verdict") != "reject":
            continue
        if direction is not None and str(r.get("direction") or "") != str(direction):
            continue
        if str(r.get("reason")) not in BAD_REASONS:
            continue
        bad.add(str(r.get("canonical_id") or "|".join(r.get("formula") or [])))
    return bad


def family_stats(records: list[dict] | None = None, top: int = 10) -> list[dict]:
    """按 `canonical_id` 统计"同一族被尝试了多少次、最强 ICIR"（发现'一族霸榜'）"""
    rs = records if records is not None else load()
    agg: dict[str, dict] = {}
    for r in rs:
        k = str(r.get("canonical_id") or "|".join(r.get("formula") or []))
        if not k:
            continue
        s = agg.setdefault(k, {"canonical_id": k, "readable": r.get("readable"),
                               "n": 0, "pass": 0, "best_icir": None, "last_ts": None})
        s["n"] += 1
        if r.get("verdict") == "pass":
            s["pass"] += 1
        try:
            ic = abs(float(r.get("icir")))
            s["best_icir"] = ic if s["best_icir"] is None else max(s["best_icir"], ic)
        except (TypeError, ValueError):
            pass
        if r.get("ts") and (s["last_ts"] is None or str(r["ts"]) > str(s["last_ts"])):
            s["last_ts"] = r["ts"]
    return sorted(agg.values(), key=lambda x: -x["n"])[:int(top)]


def stats_by_direction(records: list[dict] | None = None) -> dict[str, dict]:
    """按方向统计（agenda.progress 的另一份口径：含 run_mode 区分）"""
    rs = records if records is not None else load()
    out: dict[str, dict] = {}
    for r in rs:
        d = str(r.get("direction") or "") or "(未归属)"
        s = out.setdefault(d, {"attempts": 0, "pass": 0, "full": 0, "dry": 0})
        s["attempts"] += 1
        s["pass"] += 1 if r.get("verdict") == "pass" else 0
        s["full" if r.get("run_mode") == "full" else "dry"] += 1
    return out


def summary(records: list[dict] | None = None) -> dict:
    """整体摘要（brain API / 报告用）"""
    rs = records if records is not None else load()
    by_reason: dict[str, int] = {}
    for r in rs:
        by_reason[str(r.get("reason") or "?")] = by_reason.get(str(r.get("reason") or "?"), 0) + 1
    ts = sorted(str(r.get("ts") or "") for r in rs if r.get("ts"))
    return {"n": len(rs),
            "by_direction": stats_by_direction(rs),
            "by_stage": {k: sum(1 for r in rs if r.get("stage") == k)
                         for k in ("stage_a", "stage_b")},
            "by_verdict": {k: sum(1 for r in rs if r.get("verdict") == k)
                           for k in ("pass", "reject")},
            "by_reason": dict(sorted(by_reason.items(), key=lambda kv: -kv[1])),
            "top_families": family_stats(rs, top=8),
            "oldest_ts": ts[0] if ts else None, "newest_ts": ts[-1] if ts else None,
            "path": str(MEM_PATH)}


def prompt_block(direction: str | None = None, records: list[dict] | None = None,
                 limit: int = 25) -> str:
    """给 LLM 生成引擎的"别再试这些"文本块（可直接拼进 prompt）

    * 已证伪家族（最多 `limit` 条）：可读式 + 淘汰原因；
    * 已通过家族（最多 5 条）：提示"已有，别重复"。
    """
    rs = records if records is not None else load()
    bad = [r for r in rs if r.get("run_mode") == "full" and r.get("stage") == "stage_a"
           and r.get("verdict") == "reject"
           and (direction is None or str(r.get("direction") or "") == str(direction))]
    good = [r for r in rs if r.get("run_mode") == "full" and r.get("verdict") == "pass"
            and (direction is None or str(r.get("direction") or "") == str(direction))]
    if not bad and not good:
        return ""
    seen: set[str] = set()
    lines = ["## 历史经验（来自本仓经验记忆，勿重复）", ""]
    if good:
        lines.append("已被验证过（别再生成同族）：")
        for r in good[-5:]:
            rd = r.get("readable") or ""
            if rd and rd not in seen:
                seen.add(rd)
                lines.append(f"- {rd}（ICIR={r.get('icir')}）")
    if bad:
        lines += ["", f"已证伪（最多列 {limit} 条，方向={direction or '全部'}）："]
        n = 0
        for r in bad[::-1]:
            rd = r.get("readable") or ""
            if not rd or rd in seen:
                continue
            seen.add(rd)
            lines.append(f"- {rd} → {r.get('reason')}（ICIR={r.get('icir')}）")
            n += 1
            if n >= limit:
                break
    return "\n".join(lines)

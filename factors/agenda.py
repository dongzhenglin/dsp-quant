# -*- coding: utf-8 -*-
r"""factors/agenda.py — 因子研究议程（方向 / 假设 / 配额）★R712

## 为什么要这一层（对标 github.com/qusong0627/QuantMind 的什么）

QuantMind 的 alpha_agent 有三个"研究组织"层面的东西（本仓此前完全没有）：

1. `direction_decompose.py` / `direction_sampling.py` / `direction_quota.py` / `direction_batches.py`
   —— 把"挖因子"拆成**研究方向**，每个方向有**配额**与**批次**，而不是把预算平均撒在公式空间里；
2. `factor_pool_diversity.py` / `factor_pool_memory.py` / `experience_memory.py`
   —— 池子有**记忆**（哪些尝试过、成败如何），下一轮据此选方向；
3. `research_pipeline.py` / `research_budget.py` / `research_requests.py`
   —— 研究是**有预算、有队列、可对账**的作业，不是一次性脚本。

`alphaagent` 侧则把这条链做成 RD 循环：`hypothesis_gen → hypothesis2experiment → coder → runner
→ summarizer`（`app/qlib_rd_loop/conf.py`），其中 `hypothesis_gen` 就是"研究方向/假设"的生成者。

本仓 `factors/factory` 的**生成/求值/打分/验证**四层已经很硬，但**没有"研究方向"这个对象**：
`--theme` 只是一个写进文件名的字符串，预算全凭 population×generations，**跑完不知道"哪个假设被证伪"**。
本模块补的就是这一层：**方向 = 有假设、有配额、有状态、有产出的对象**。

## 与既有模块的分工（不要重叠）

| 层 | 模块 | 职责 |
|---|---|---|
| 研究议程 | **本模块** `factors/agenda.py` | 方向/假设/配额/状态；**分配预算**；按方向汇总产出 |
| 经验记忆 | `factors/memory.py` | 每一条尝试的成败（含被淘汰原因），跨轮累积 |
| 反馈规划 | `factors/feedback.py` | 从"一次运行的证据 + 记忆"给出下一轮建议 |
| 生成/打分 | `factors/factory/*` | 公式生成、Stage A/B、九步门槛（不改口径） |

★ 本模块**不生成公式、不打分、不写池**；它只回答三件事：**这轮该往哪挖、挖了多少、还值不值得挖**。

## 配置（`config/factor_agenda.yaml`，缺失回退 `.example`，再缺回退 DEFAULTS）

```yaml
directions:
  - id: D01
    name: 缩量回调后反弹
    hypothesis: 换手率回落且价格在 20 日低位，随后有均值回复
    quota: 0.30          # 生成预算占比（自动归一化）
    status: active       # active | paused | blocked | done
    tags: [量价, 反转]
policy:
  min_quota: 0.05
  max_active: 6
  require_hypothesis: true
  auto_pause_after: 3    # 连续 N 轮该方向 0 产出 ⇒ 建议暂停（只建议，不自动改）
```

## 用法

    from factors.agenda import load, validate, allocate, progress, suggestions
    ag = load(); errs = validate(ag)
    alloc = allocate(ag, n=120)                  # {'D01': 36, 'D02': 24, ...} 确定性最大余数法
    prog = progress(ag, memory_records)          # 每方向：尝试数 / Stage A 过 / Stage B 过 / 最近一次
    sug  = suggestions(ag, prog)                 # 建议（只读，不改配置）
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["CONFIG", "CONFIG_FALLBACK", "DEFAULTS", "STATUSES", "load", "validate",
           "active_directions", "normalize_quota", "allocate", "progress", "suggestions",
           "find", "render_plan"]

CONFIG = BASE / "config" / "factor_agenda.yaml"
CONFIG_FALLBACK = BASE / "config" / "factor_agenda.yaml.example"
STATUSES = ("active", "paused", "blocked", "done")

DEFAULTS = {
    "version": 1,
    "directions": [
        {"id": "D01", "name": "缩量回调后反弹",
         "hypothesis": "换手率回落且价格处于近 20 日低位，随后出现均值回复",
         "quota": 0.35, "status": "active", "tags": ["量价", "反转"]},
        {"id": "D02", "name": "量价背离",
         "hypothesis": "价格创新高但成交量/成交额未同步放大，后续动量衰减",
         "quota": 0.35, "status": "active", "tags": ["量价"]},
        {"id": "D03", "name": "波动压缩后突破",
         "hypothesis": "低波动 + 接近阶段高点，波动压缩后的方向选择偏向延续",
         "quota": 0.30, "status": "active", "tags": ["波动", "突破"]},
    ],
    "policy": {"min_quota": 0.05, "max_active": 6, "require_hypothesis": True,
               "auto_pause_after": 3},
}


# ---------------------------------------------------------------- 读取 / 校验
def load(path: str | Path | None = None) -> dict:
    """读议程（缺失 → `.example` → DEFAULTS）；返回带 `warnings`/`source` 的 dict"""
    warn: list[str] = []
    p = Path(path) if path else (CONFIG if CONFIG.exists() else CONFIG_FALLBACK)
    doc: dict = {}
    if Path(p).exists():
        try:
            doc = yaml.safe_load(Path(p).read_text(encoding="utf-8")) or {}
        except Exception as e:                                     # noqa: BLE001
            warn.append(f"议程解析失败（回退内置默认）：{type(e).__name__}: {e}")
            doc = {}
    else:
        warn.append(f"未找到 {CONFIG}（也未见 .example）⇒ 使用内置 3 个方向")
    dirs = doc.get("directions")
    if not isinstance(dirs, list) or not dirs:
        warn.append("directions 缺失/为空 ⇒ 回退内置 3 个方向")
        dirs = [dict(d) for d in DEFAULTS["directions"]]
    pol = dict(DEFAULTS["policy"])
    pol.update({k: v for k, v in (doc.get("policy") or {}).items() if v is not None})
    out = {"version": doc.get("version") or 1, "directions": dirs, "policy": pol,
           "source": str(p), "warnings": warn}
    return out


def validate(ag: dict) -> list[str]:
    """议程校验（返回错误列表；空 = 通过）"""
    errs: list[str] = []
    pol = ag.get("policy") or {}
    dirs = ag.get("directions") or []
    if not isinstance(dirs, list) or not dirs:
        return ["directions 必须是非空数组"]
    ids: set[str] = set()
    active = 0
    total_q = 0.0
    for i, d in enumerate(dirs):
        if not isinstance(d, dict):
            errs.append(f"directions[{i}] 必须是映射")
            continue
        did = str(d.get("id") or "").strip()
        if not did:
            errs.append(f"directions[{i}].id 不能为空")
        elif did in ids:
            errs.append(f"id 重复：{did}")
        else:
            ids.add(did)
        if not str(d.get("name") or "").strip():
            errs.append(f"{did or i}: name 不能为空")
        st = d.get("status", "active")
        if st not in STATUSES:
            errs.append(f"{did or i}: status={st!r} 必须是 {STATUSES} 之一")
        if pol.get("require_hypothesis", True) and not str(d.get("hypothesis") or "").strip():
            errs.append(f"{did or i}: 必须写 hypothesis（方向 ≠ 名字，要能证伪）")
        try:
            q = float(d.get("quota", 0))
        except (TypeError, ValueError):
            errs.append(f"{did or i}: quota 不是数字")
            q = 0.0
        if q <= 0:
            errs.append(f"{did or i}: quota 必须 > 0")
        if q < float(pol.get("min_quota", 0)):
            errs.append(f"{did or i}: quota={q} 低于 policy.min_quota={pol.get('min_quota')}")
        if st == "active":
            active += 1
            total_q += q
    if active == 0:
        errs.append("没有任何 active 方向 ⇒ 生成预算无处分配")
    if active > int(pol.get("max_active", 99)):
        errs.append(f"active 方向 {active} 个 > policy.max_active={pol.get('max_active')}"
                    f"（预算摊薄后每个方向都不足以证伪）")
    if total_q <= 0:
        errs.append("active 方向 quota 合计必须 > 0")
    return errs


def active_directions(ag: dict) -> list[dict]:
    return [d for d in (ag.get("directions") or []) if d.get("status", "active") == "active"]


def find(ag: dict, did: str) -> dict | None:
    for d in ag.get("directions") or []:
        if str(d.get("id")) == str(did):
            return d
    return None


def normalize_quota(ag: dict) -> dict[str, float]:
    """active 方向的 quota 归一化到合计 1（非 active 记 0）"""
    act = active_directions(ag)
    tot = sum(float(d.get("quota") or 0) for d in act)
    if tot <= 0:
        return {}
    return {str(d["id"]): float(d.get("quota") or 0) / tot for d in act}


# ---------------------------------------------------------------- 预算分配
def allocate(ag: dict, n: int) -> dict[str, int]:
    """把 `n` 个生成名额按配额分到各 active 方向（**最大余数法**，确定性）

    * 先按 `floor(n·w)` 分配，剩余名额给"小数部分最大"的方向（同分按方向 id 升序，保证可复现）；
    * 返回 `{direction_id: k}`；`k` 可能为 0（配额极小的方向在名额少时拿不到，这是正确行为）。
    * ★为什么不四舍五入：四舍五入会**超分**（总额 ≠ n），后续无法对账。
    """
    n = int(n)
    if n <= 0:
        return {}
    w = normalize_quota(ag)
    if not w:
        return {}
    raw = {k: n * v for k, v in w.items()}
    base = {k: int(math.floor(x)) for k, x in raw.items()}
    left = n - sum(base.values())
    if left > 0:
        order = sorted(raw, key=lambda k: (-(raw[k] - base[k]), k))
        for k in order[:left]:
            base[k] += 1
    return dict(sorted(base.items()))


# ---------------------------------------------------------------- 产出统计
def progress(ag: dict, records: list[dict]) -> dict[str, dict]:
    """按方向汇总记忆记录 → `{did: {attempts, runs, stage_a_pass, stage_b_pass, last_ts, best_icir}}`

    * `records`：`factors/memory.py` 的记录（字段见其模块头；缺 `direction` 的记 `"(未归属)"`）；
    * `runs` = **不同的 run_id 个数** —— "暂停"判据必须跨轮（同一轮 26 条全灭 ≠ 该方向该停）；
    * 只统计**本议程里存在的方向**，其余归 `"(未归属)"` 单独列出（不吞掉，便于发现"漏标方向"）。
    """
    known = {str(d.get("id")) for d in (ag.get("directions") or [])}
    blank = lambda: {"attempts": 0, "runs": 0, "stage_a_pass": 0, "stage_b_pass": 0,  # noqa: E731
                     "last_ts": None, "best_icir": None}
    out: dict[str, dict] = {k: blank() for k in sorted(known)}
    out["(未归属)"] = blank()
    seen_runs: dict[str, set] = {}
    for r in records or []:
        k = str(r.get("direction") or "").strip() or "(未归属)"
        if k not in out:
            out[k] = blank()
        slot = out[k]
        slot["attempts"] += 1
        rid = str(r.get("run_id") or "")
        if rid:
            seen_runs.setdefault(k, set()).add(rid)
            slot["runs"] = len(seen_runs[k])
        if r.get("stage") == "stage_a" and r.get("verdict") == "pass":
            slot["stage_a_pass"] += 1
        if r.get("stage") == "stage_b" and r.get("verdict") == "pass":
            slot["stage_b_pass"] += 1
        ic = r.get("icir")
        if ic is not None:
            try:
                ic = abs(float(ic))
                slot["best_icir"] = ic if slot["best_icir"] is None else max(slot["best_icir"], ic)
            except (TypeError, ValueError):
                pass
        ts = r.get("ts")
        if ts and (slot["last_ts"] is None or str(ts) > str(slot["last_ts"])):
            slot["last_ts"] = ts
    return out


def suggestions(ag: dict, prog: dict[str, dict]) -> list[dict]:
    """按"跨轮 0 产出"给出**建议**（只读：不改配置、不自动暂停）

    判据（保守，避免"一轮噪声把方向判死"）：
      * `runs >= auto_pause_after` 且 Stage A 通过 0 条 ⇒ 建议 `paused`；
      * 已跑但轮数不够（runs < auto_pause_after）且 Stage A 0 ⇒ 建议"继续跑 N 轮再判"；
      * Stage A 有通过、Stage B 0 ⇒ 建议"收紧口径/换持有期"（状态不变）；
      * 从未尝试（attempts=0）⇒ 建议"本轮补跑"。
    """
    thr = int((ag.get("policy") or {}).get("auto_pause_after", 3))
    out: list[dict] = []
    for did, s in sorted(prog.items()):
        if did == "(未归属)":
            continue
        a, runs = int(s["attempts"]), int(s.get("runs") or 0)
        sa, sb = int(s["stage_a_pass"]), int(s["stage_b_pass"])
        if a == 0:
            out.append({"direction": did, "action": "补跑", "reason": "本轮从未尝试",
                        "evidence": {"attempts": 0, "runs": 0}})
        elif sa == 0 and runs >= thr:
            out.append({"direction": did, "action": "paused",
                        "reason": f"跨 {runs} 轮（{a} 次尝试）Stage A 全灭 ⇒ 该假设大概率不成立",
                        "evidence": {"attempts": a, "runs": runs, "best_icir": s["best_icir"]}})
        elif sa == 0:
            out.append({"direction": did, "action": "继续跑",
                        "reason": f"仅 {runs} 轮（需 ≥{thr} 轮）Stage A 仍 0；样本不足，别急着暂停",
                        "evidence": {"attempts": a, "runs": runs, "best_icir": s["best_icir"]}})
        elif sb == 0 and sa > 0:
            out.append({"direction": did, "action": "收紧口径",
                        "reason": f"Stage A 过 {sa} 条但组合层 0 条 ⇒ 换持有期/加去重/降容量",
                        "evidence": {"attempts": a, "runs": runs, "stage_a_pass": sa}})
    return out


def render_plan(ag: dict, alloc: dict[str, int], prog: dict | None = None) -> str:
    """人读版：方向 × 配额 × 名额 ×（可选）产出（Markdown）"""
    lines = [f"# 因子研究议程（{len(ag.get('directions') or [])} 个方向，"
             f"active {len(active_directions(ag))}）", "",
             f"- 来源：`{Path(str(ag.get('source') or '')).name}`"
             f"｜policy: max_active={ag['policy'].get('max_active')}, "
             f"min_quota={ag['policy'].get('min_quota')}", ""]
    if alloc:
        lines += ["| 方向 | 名称 | 配额占比 | 本轮名额 | 假设 |", "|---|---|---|---|---|"]
        w = normalize_quota(ag)
        for d in ag.get("directions") or []:
            did = str(d.get("id"))
            lines.append(f"| {did} | {d.get('name')} | {round(w.get(did, 0), 3)} | "
                         f"{alloc.get(did, 0)} | {str(d.get('hypothesis') or '')[:40]} |")
    if prog:
        lines += ["", "| 方向 | 尝试 | Stage A 过 | Stage B 过 | 最佳\\|ICIR\\| | 最近 |",
                  "|---|---|---|---|---|---|"]
        for did, s in sorted(prog.items()):
            lines.append(f"| {did} | {s['attempts']} | {s['stage_a_pass']} | {s['stage_b_pass']} | "
                         f"{s['best_icir']} | {s['last_ts'] or '—'} |")
    if ag.get("warnings"):
        lines += ["", "## 告警"] + [f"- {w}" for w in ag["warnings"]]
    return "\n".join(lines) + "\n"

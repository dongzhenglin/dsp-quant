# -*- coding: utf-8 -*-
r"""factors/factory/generator.py — 候选公式生成器（AlphaGPT 的"生成器"在本仓的三种落地）

AlphaGPT 原始生成器是一个小 Transformer，用 REINFORCE 以回测分数为奖励迭代。本仓提供
**三个等价接口的引擎**（同一份词表、同一套求值/打分；`engine` 参数切换）：

| engine | 实现 | 何时用 | 成本 |
|---|---|---|---|
| `evolution` | **奖励驱动进化搜索**：严格掩码采样初始种群 → 评估 → 精英保留 → 子树变异/交叉 → 下一代（`reward_a` 即适应度） | 无人值守批量挖矿（默认） | 中 |
| `random` | 纯随机合法采样（对照组基线） | 验证"奖励反馈是否真的有用" | 低 |
| `llm` | 读入 **LLM 产出的候选公式 JSON**（`--candidates`），走同一套校验/求值/打分 | 智能体/大模型产出公式时 | 极低 |
| `mixed` | 先 LLM 候选入池，再做 evolution | 人机迭代 | 中 |

★ 为什么用"进化"而不是照搬 REINFORCE：本机 **无 torch**（`.venv` 实测无该包），且
  AlphaGPT 的策略梯度本质是「奖励高的公式结构被更多采样」——进化搜索的
  选择-变异-交叉是同一件事的**无梯度实现**，且天然是"文法保持"的（见 `vm.spans`）。
  这是**替代实现，不是等价复刻**，报告里必须如实标注（勿把它写成"复现了 REINFORCE"）。

★ 严格 action masking：见 `vm.sample` —— 剩余步数不够填坑时必须选叶子，
  从源头消灭语法垃圾（AlphaGPT `get_strict_mask` 蒸馏）。

★ R709（2026-11-28）在"生成器"这一层补了四件事（都可在配置里关，关掉即回退旧行为）：
  · **精英同族配额** `select_elites`：同 canonical_id / token Jaccard>阈值 只留一条，
    不足回填 —— 治"top-N 全是一族、交叉在族内空转"；
  · **多样性坍塌监控 + 正交注入**（`diversity.py`）：每代给精英做结构+信号体检，
    坍塌就注入"精英的变异体里最正交的那几条"（纯随机新个体没有适应度优势，实测存活 0/8）；
  · **多目标（多期限）联合打分**（`multitask.py`，默认关）：见 reward.py / 配置 multitask 块；
  · **优势归一化** `_advantage`：只用于跨代/跨轮可比与报告，**同代排序不变**（诚实条款见函数注释）。

用法：
    from factors.factory.generator import evolve, load_llm_candidates, build_llm_prompt
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.panel import rank                                     # noqa: E402
from factors.factory.reward import evaluate_candidate                        # noqa: E402
from factors.factory import diversity as _div                                # noqa: E402
from factors.factory.vm import crossover, mutate, sample, token_stats, validate  # noqa: E402

__all__ = ["sample_population", "evolve", "random_baseline", "load_llm_candidates",
           "build_llm_prompt", "dedup_tokens", "select_elites"]


def _key(tokens) -> tuple:
    return tuple(tokens)


def _jaccard(a, b) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / max(1, len(sa | sb))


def _same_family(a: dict, b: dict, jac_max: float) -> bool:
    """两条记录是否"同一族"：同 canonical_id（剥单调包装后的规范型）**或** token 集合高度重叠

    ★ 为什么两层：canonical_id 抓不到"同族不同式"（`ADD(x,y)` vs `SUB(x,NEG(y))` 语义等价但
      规范型不同）；token Jaccard 抓不到"包装"以外的等价。两者并用，代价只是一次集合运算。
    """
    ca, cb = a.get("canonical_id"), b.get("canonical_id")
    if ca and cb and ca == cb:
        return True
    return _jaccard(a.get("tokens") or [], b.get("tokens") or []) > float(jac_max)


def select_elites(ok: list[dict], elite_n: int, jac_max: float = 0.8,
                  dedup: bool = True) -> tuple[list[dict], dict]:
    """按 reward 降序选精英，**同族配额**（每条族最多 1 条），不足则回填

    返回 `(elites, info)`；`info` 记录跳过多少条同族、回填多少条（归档可复算）。
    ★ 为什么需要：旧实现 `ok[:elite_n]` 让**同一族**的 10 条公式占满精英池 ⇒ 交叉/变异都在族内
      发生，代数增加但**有效搜索方向不增加**（= 种群秩坍塌，见 `diversity.py` 模块头）。
      这是 AlphaGPT `StableRankMonitor` 在公式空间观察到的那件事的**选择层对策**。
    """
    ranked = sorted(ok, key=lambda r: -float(r.get("reward_a", -9)))
    if not dedup:
        return ranked[:elite_n], {"mode": "reward_only", "skipped_same_family": 0, "backfilled": 0}
    chosen, skipped = [], 0
    for r in ranked:
        if len(chosen) >= elite_n:
            break
        if any(_same_family(r, c, jac_max) for c in chosen):
            skipped += 1
            continue
        chosen.append(r)
    backfilled = 0
    if len(chosen) < elite_n:                       # 回填：族不够就按 reward 补（不让精英池饿死）
        have = {id(x) for x in chosen}
        for r in ranked:
            if len(chosen) >= elite_n:
                break
            if id(r) not in have:
                chosen.append(r)
                backfilled += 1
    return chosen, {"mode": "same_family_quota", "jaccard_max": float(jac_max),
                    "skipped_same_family": skipped, "backfilled": backfilled}


def _advantage(recs: list[dict]) -> dict:
    """优势归一化 `adv=(r−mean)/std`（★AlphaGPT `engine.py` 的 adv 同式）

    ★ **诚实条款（勿夸大）**：`adv` 是 reward 的**单调变换** ⇒ 在**同一代内不改变排序**
      （精英选择结果与不归一化完全一致）。它在本仓的用途只有两个：
      ① 让 **跨代/跨轮** 的"最优分"可比（reward_a 的量级随门槛/词表变化而漂移）；
      ② 报告里给出"这批候选相对本代平均强多少个标准差"，便于人读。
      **不**声称它提升了选择质量（那是 `select_elites` 的同族配额在做的事）。
    """
    vals = [float(r.get("reward_a", -9)) for r in recs if r.get("reward_a") is not None]
    if not vals:
        return {"n": 0, "mean": None, "std": None, "best_adv": None}
    m = float(np.mean(vals))
    s = float(np.std(vals))
    best = max(vals)
    return {"n": len(vals), "mean": round(m, 4), "std": round(s, 4),
            "best_adv": (round((best - m) / s, 3) if s > 0 else None)}


def dedup_tokens(pop: list[list[str]]) -> list[list[str]]:
    """去掉完全相同的公式（保序）"""
    seen, out = set(), []
    for t in pop:
        k = _key(t)
        if k in seen:
            continue
        seen.add(k)
        out.append(list(t))
    return out


def sample_population(vocab, rng: random.Random, n: int, max_len: int) -> list[list[str]]:
    """严格掩码采样 n 条合法公式（自动去重；不足则继续补采）"""
    out, tries = [], 0
    seen = set()
    while len(out) < n and tries < n * 40:
        tries += 1
        t = sample(rng, vocab.feature_names, vocab.ops, max_len=max_len,
                   leaf_bias=float(vocab.search.get("leaf_bias", 0.55)))
        if not t:
            continue
        k = _key(t)
        if k in seen:
            continue
        seen.add(k)
        out.append(t)
    return out


def evolve(vocab, feat_mats: dict, fwd, anchors: dict, logger=None,
           llm_candidates: list[list[str]] | None = None,
           fwd_ranks: dict | None = None, mt: dict | None = None) -> dict:
    """奖励驱动进化搜索（默认引擎）。

    * 适应度 = `reward.evaluate_candidate(...)["reward_a"]`（代理分，见 reward.py 模块头）；
    * 精英保留 = `elite_frac`，但**同族配额**（`select_elites`：同 canonical_id / token Jaccard>阈值
      只留一条）⇒ 精英池覆盖多个族，交叉不在族内空转；
    * 子代 = 精英变异 ⊕ 精英/随机交叉 ⊕ 少量全新采样（防早熟）；
    * ★多样性坍塌监控（`diversity.py`，配置 `search.diversity`）：每 `check_every` 代对精英做
      「结构 + 信号」体检，判定坍塌（彼此几乎是同一条因子）⇒ **注入正交候选**；
    * 每代统计写入 history（可复算、可展示），并保留**全部**评估记录供如实统计淘汰原因。
    """
    s = vocab.search
    rng = random.Random(int(s.get("seed", 20261005)))
    pop_n, gens, max_len = int(s["population"]), int(s["generations"]), int(s["max_len"])
    elite_n = max(2, int(round(pop_n * float(s.get("elite_frac", 0.25)))))
    cx_rate = float(s.get("crossover_rate", 0.30))
    leaf_bias = float(s.get("leaf_bias", 0.55))
    topn, step = int(vocab.domain["topn"]), int(vocab.domain["rebalance"])
    dv_cfg = s.get("diversity") or {}
    dvc = _div.resolve(dv_cfg)
    elite_dedup = bool(dv_cfg.get("elite_dedup", True)) if isinstance(dv_cfg, dict) else True
    elite_jac = float(dv_cfg.get("elite_jaccard_max", 0.8)) if isinstance(dv_cfg, dict) else 0.8

    cache: dict[tuple, dict] = {}
    history: list[dict] = []
    a_ranks = {k: rank(v) for k, v in anchors.items()}      # 锚点 rank 只算一次（省 40% 评估开销）

    def ev(tokens) -> dict:
        k = _key(tokens)
        if k not in cache:
            rec = evaluate_candidate(tokens, vocab, feat_mats, fwd, anchors, topn=topn, step=step,
                                     anchor_ranks=a_ranks, fwd_ranks=fwd_ranks, mt=mt)
            cache[k] = rec
        return cache[k]

    def say(msg):
        if logger:
            logger(msg)

    seed_pop = sample_population(vocab, rng, pop_n, max_len)
    n_llm = 0
    if llm_candidates:
        llm = [list(t) for t in llm_candidates if validate(t, vocab.feature_names, vocab.ops)]
        n_llm = len(llm)
        seed_pop = dedup_tokens(llm + seed_pop)[:max(pop_n, len(llm))]
        say(f"[生成器] LLM 候选注入 {n_llm} 条（合法且去重后并入初始种群）")

    injected_total = 0
    pop = seed_pop
    for g in range(gens):
        recs = [ev(t) for t in pop]
        ok = [r for r in recs if r.get("ok")]
        ok.sort(key=lambda r: -float(r.get("reward_a", -9)))
        adv = _advantage(recs)
        best = ok[0] if ok else (recs[0] if recs else None)
        hist = {
            "gen": g + 1, "n": len(recs), "n_valid": len(ok),
            "reward_mean": round(float(np.mean([r.get("reward_a", -3) for r in recs])), 4) if recs else None,
            "reward_best": round(float(best.get("reward_a", -3)), 4) if best else None,
            "best_readable": best.get("readable") if best else None,
            "best_icir": best.get("icir") if best else None,
            "n_pass_icir": sum(1 for r in ok
                               if abs(float(r.get("icir") or 0)) > float(vocab.gates["icir_gate"])
                               and not r.get("year_flip")),
            "n_pass_dedup": sum(1 for r in ok
                                if r.get("max_abs_corr") is not None
                                and abs(r["max_abs_corr"]) <= float(vocab.gates["dedup_gate"])),
            # ★R709：优势归一化（仅记录/跨代可比；同代排序不变，见 _advantage 诚实条款）
            "advantage": adv,
        }
        history.append(hist)

        elites, sel_info = select_elites(ok, elite_n, jac_max=elite_jac, dedup=elite_dedup)
        hist["elite_selection"] = sel_info
        # ★R709：把**实际用于繁殖的精英**记进 history —— 事后画像（top-k by reward）测不到
        #   "同族配额"的效果（配额改的是精英池，不是最终排行榜）。这里留痕才能被 A/B 复算。
        hist["elite_tokens"] = [list(r["tokens"]) for r in elites]

        # ---- ★R709 多样性坍塌监控 + 自适应注入（AlphaGPT StableRank/LoRD 迁移）----
        injected, take = 0, []
        if dvc["enabled"] and ok and (g % int(dvc["check_every"]) == 0):
            k_top = min(int(dvc["top_k"]), len(ok))
            top = ok[:k_top]
            mats = _div.elite_mats([r["tokens"] for r in top], feat_mats, fwd, vocab.ops)
            if len(mats) >= 2:
                base_ranks = [rank(m) for m in mats]
                dv = _div.assess(mats, [r["tokens"] for r in top][:len(mats)],
                                 canonical_ids=[r.get("canonical_id") for r in top][:len(mats)],
                                 cfg=dv_cfg, ranks=base_ranks)
                hist["diversity"] = dv
                if dv["collapse"] and int(dvc["inject_n"]) > 0:
                    # ★候选池 = **精英的变异体** ⊕ 全新随机采样。
                    #   为什么先变异：纯随机新个体在当前预算下**没有任何适应度优势**，注入后
                    #   下一代就被奖励梯度淘汰（实测 2026-11-28 首轮：注入 8 条、存活 0 条，
                    #   精英池 ρ̄ 0.262→0.214 但最终排行不变）。变异体既"离精英正交"又"还在
                    #   高分区附近"，才可能活下来 —— 这是把 LoRD 的"约束方向"落到搜索上的关键一步。
                    pool: list[list[str]] = []
                    for _ in range(max(4, int(dvc["inject_n"]) * 2)):
                        parent = rng.choice([r["tokens"] for r in ok[:max(3, len(ok) // 4)]])
                        m = mutate(rng, parent, vocab.feature_names, vocab.ops, max_len=max_len)
                        if m and validate(m, vocab.feature_names, vocab.ops):
                            pool.append(m)
                    pool += sample_population(vocab, rng, max(8, int(dvc["inject_n"]) * 3), max_len)
                    take, diag = _div.pick_orthogonal(
                        pool, base_ranks, feat_mats, fwd,
                        ortho_max=float(dvc["inject_ortho_max"]), n=int(dvc["inject_n"]),
                        ops=vocab.ops)
                    injected = len(take)
                    injected_total += injected
                    hist["diversity"]["injected"] = injected
                    hist["diversity"]["inject_pool"] = {"n_mutants": len(pool) - max(
                        8, int(dvc["inject_n"]) * 3), "n_fresh": max(8, int(dvc["inject_n"]) * 3)}
                    hist["diversity"]["inject_diag"] = diag[:12]
                    hist["injected_tokens"] = [list(t) for t in take]
                    say(f"[生成器] ★多样性坍塌（{'；'.join(dv['reasons'])}）"
                        f"⇒ 注入正交候选 {injected} 条（pool={len(pool)}，先变异后采样）")
                else:
                    hist["diversity"]["injected"] = 0

        say(f"[生成器] 第{g+1}/{gens}代：合法 {hist['n_valid']}/{hist['n']}，"
            f"reward 最优 {hist['reward_best']}，ICIR 过门槛 {hist['n_pass_icir']}，"
            f"去重过 {hist['n_pass_dedup']}；最优式 {hist['best_readable']}")

        if g == gens - 1:
            break
        elites_tok = [r["tokens"] for r in elites] or [list(t) for t in pop[:elite_n]]
        children: list[list[str]] = []
        while len(children) < pop_n - elite_n:
            r = rng.random()
            if r < cx_rate and len(elites_tok) >= 2:
                a, b = rng.sample(elites_tok, 2)
                c = crossover(rng, a, b, vocab.feature_names, vocab.ops, max_len=max_len)
                if c and validate(c, vocab.feature_names, vocab.ops):
                    children.append(c)
                    continue
            parent = rng.choice(elites_tok) if elites_tok else rng.choice(pop)
            m = mutate(rng, parent, vocab.feature_names, vocab.ops, max_len=max_len)
            if m and validate(m, vocab.feature_names, vocab.ops):
                children.append(m)
                continue
            fresh = sample(rng, vocab.feature_names, vocab.ops, max_len=max_len, leaf_bias=leaf_bias)
            if fresh:
                children.append(fresh)
        # 每代保留 1-2 条全新随机个体（防早熟/防种群坍缩）
        for _ in range(2):
            fresh = sample(rng, vocab.feature_names, vocab.ops, max_len=max_len, leaf_bias=leaf_bias)
            if fresh:
                children.append(fresh)
        # ★注入的正交候选直接进子代（下一轮会被评估；它们的"正交"是**对上一代精英**算的，
        #   下一代精英可能变 ⇒ 注入不是一次性保证，而是每代复查的闭环）
        if injected and take:
            children = list(take) + children
        pop = dedup_tokens(elites_tok + children)[:pop_n]
        if len(pop) < pop_n:
            pop += sample_population(vocab, rng, pop_n - len(pop), max_len)

    cands = sorted(cache.values(), key=lambda r: -float(r.get("reward_a", -9)))
    return {"engine": ("mixed" if n_llm else "evolution"), "llm_seeded": n_llm,
            "history": history, "evaluated": len(cache), "candidates": cands,
            "diversity": {"enabled": bool(dvc["enabled"]), "config": dvc,
                          "injected_total": injected_total,
                          "note": ("精英群体检（结构+信号）→ 坍塌即注入正交候选；"
                                   "借自 AlphaGPT 的 StableRankMonitor/LoRD 机制，"
                                   "但动作方向相反（本仓要搜索广度，不是低秩正则）")}}


def random_baseline(vocab, feat_mats: dict, fwd, anchors: dict, logger=None,
                    fwd_ranks: dict | None = None, mt: dict | None = None) -> dict:
    """对照组：纯随机合法采样（同样的条数）——用于验证"奖励反馈是否真的有用"。"""
    s = vocab.search
    rng = random.Random(int(s.get("seed", 20261005)) + 1)
    n = int(s["population"]) * int(s["generations"])
    pop = sample_population(vocab, rng, n, int(s["max_len"]))
    topn, step = int(vocab.domain["topn"]), int(vocab.domain["rebalance"])
    a_ranks = {k: rank(v) for k, v in anchors.items()}
    recs = [evaluate_candidate(t, vocab, feat_mats, fwd, anchors, topn=topn, step=step,
                               anchor_ranks=a_ranks, fwd_ranks=fwd_ranks, mt=mt) for t in pop]
    ok = [r for r in recs if r.get("ok")]
    ok.sort(key=lambda r: -float(r.get("reward_a", -9)))
    if logger:
        logger(f"[生成器] 随机基线：采样 {len(recs)} 条，合法 {len(ok)} 条，"
               f"最优 reward {round(float(ok[0]['reward_a']), 4) if ok else None}")
    return {"engine": "random", "history": [], "evaluated": len(recs), "candidates": ok,
            "diversity": {"enabled": False, "note": "随机基线不做多样性体检（无代际选择）"}}


# ---------------------------------------------------------------- LLM 引擎（零基建）
def load_llm_candidates(path: str | Path) -> list[dict]:
    """读 LLM/智能体产出的候选公式文件。

    格式（JSON 数组，或 {"candidates": [...]}）：
        [{"tokens": ["ret20", "lowvol20", "SUB", "MA20"],
          "readable": "MA20(ret20 - lowvol20)",      # 可选（本模块会自行还原）
          "mechanism": "缩量回调后的反弹动能",         # 可选，机制说明（报告里展示）
          "theme": "量价背离"}, ...]
    """
    p = Path(path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    items = doc.get("candidates") if isinstance(doc, dict) else doc
    out = []
    for it in items or []:
        if isinstance(it, dict) and it.get("tokens"):
            out.append(it)
        elif isinstance(it, list):                     # 允许直接给 token 数组
            out.append({"tokens": it})
    return out


def build_llm_prompt(vocab, covered: list[str] | None = None, n: int = 20,
                     theme: str = "量价结构", forbidden: list[str] | None = None) -> str:
    """按**当前词表**自动生成 LLM 提示词（零基建的 LLM 引擎入口）。

    ★ 铁律（历史 trial 实证）：
      1. 只输出**逆波兰式 token 序列**（叶子在前、算子在后的前缀式写法一律非法）；
      2. token 必须用**符号名**，禁止数字索引；
      3. 已被池内因子覆盖的赛道要显式排除（同构项 = 信息，反馈给下一轮提示词）。
    """
    feats = sorted(vocab.features)
    ops = sorted(vocab.ops)
    arities = {k: int(vocab.ops[k]["arity"]) for k in ops}
    lines = [
        "你是 A 股因子挖掘助手。用给定公式语言生成 alpha 候选，输出**逆波兰式（RPN）token 序列**。",
        "",
        f"特征叶子（{len(feats)} 个）：{', '.join(feats)}",
        f"算子（{len(ops)} 个，名后括号为 arity）：" + ", ".join(f"{k}({arities[k]})" for k in ops),
        "",
        "规则：",
        f"1. 每条公式 = token 数组，长度 ≤ {int(vocab.search.get('max_len', 11))}；"
        "遇叶子压栈、遇算子弹 arity 个操作数，终态栈必须恰为 1（叶子数 = Σ(arity−1) + 1）。",
        "2. 只输出 RPN；`MA20(SUB(ret20,lowvol20))` 这种可读前缀式**仅用于展示**，禁止作为 tokens。",
        "3. 目标：预测未来 20 交易日收益的**截面排序**能力，机制必须可解释（一句话经济逻辑）。",
        "4. 避免：常量因子、未来函数、只在一小撮股票上有值的稀疏信号、"
        "已被池内锚点覆盖的赛道。",
        f"5. 池内锚点（高度同构 = 无增量，禁用其变形）："
        f"{', '.join(vocab.anchors)}；正交目标 = 与 turn_low 相关 < "
        f"{vocab.gates.get('ortho_gate')}。",
    ]
    if forbidden:
        lines.append(f"6. 已淘汰/同构赛道（不要重复）：{'; '.join(forbidden[:40])}")
    if covered:
        lines.append(f"7. 本轮已生成过：{'; '.join(covered[:20])}")
    lines += [
        "",
        "输出 JSON（严格按此结构，不要多余文字）：",
        '{"candidates":[{"tokens":["ret20","lowvol20","SUB","MA20"],'
        '"mechanism":"一句话机制","theme":"赛道名"}]}',
        "",
        f"现在生成 {n} 条，主题：{theme}",
    ]
    return "\n".join(lines)
